"""Unit tests for the fast multi-suite rotation benchmark CLI."""

from __future__ import annotations

import json
import tempfile
import unittest
from math import isfinite
from pathlib import Path
from zipfile import ZipFile

from ok_ap_combat_simulator import benchmark as bench
from ok_ap_combat_simulator.suites import build_suite
from tests.support import run_cli

PLUGIN = """from src.combat.default_scheduler import DefaultScheduler

class TestScheduler(DefaultScheduler):
    def step(self):
        self.combat.sleep(0.5)
"""


class RotationBenchTest(unittest.TestCase):
    def test_all_suites_build_and_filters_work(self) -> None:
        all_cases = build_suite("all")
        suites = {tag for tag, _ in all_cases}
        self.assertEqual(suites, {"base", "long60", "long90", "stress", "break", "matrix"})
        self.assertGreaterEqual(len(all_cases), 120)

        filtered = build_suite("matrix", dps_char="Peipei")
        self.assertTrue(filtered)
        self.assertTrue(all(spec.team[0] == "Peipei" for _, spec in filtered))

        capped = build_suite("long", max_duration=15.0, name_filter="shalle")
        self.assertTrue(capped)
        self.assertTrue(all(spec.duration == 15.0 for _, spec in capped))

        with self.assertRaises(ValueError):
            build_suite("unknown_suite")

    def test_empty_visit_extraction_and_metrics_are_finite(self) -> None:
        cases = build_suite("matrix", name_filter="Morwyn+Mitty+LanXiangzi")
        self.assertEqual(len(cases), 1)
        report = bench.run_benchmark(cases)
        self.assertEqual(report["errors"], {})
        row = next(iter(report["results"].values()))
        self.assertTrue(isfinite(row["dps"]) and row["dps"] > 0)
        self.assertGreaterEqual(row["empty_visits"], 0)
        self.assertEqual(len(row["empty_details"]), row["empty_visits"])
        if row["empty_details"]:
            self.assertIn("skips", row["empty_details"][0])
        self.assertGreaterEqual(row["cd_skips"], 0)

    def test_real_panel_overrides_non_matrix_cases(self) -> None:
        cases = build_suite("base", real_panel=True, name_filter="shalle_abby_luruka_multiphase")
        self.assertEqual(len(cases), 1)
        _, spec = cases[0]
        self.assertEqual(spec.target["defense_ratio"], 1.0)
        self.assertEqual(spec.panels["Shalle"]["atk"], 1000.0)

    def test_compare_reports_detects_identical_and_drift(self) -> None:
        cases = build_suite("base", name_filter="peipei")
        base = bench.run_benchmark(cases)
        same = bench.compare_reports(base, base)
        self.assertEqual(same["changed_count"], 0)
        self.assertEqual(same["sum_dps_pct"], 0.0)

        mutated = json.loads(json.dumps(base))
        only_key = next(iter(mutated["results"]))
        mutated["results"][only_key]["dps"] *= 0.8
        mutated["results"][only_key]["empty_visits"] += 2
        diff = bench.compare_reports(base, mutated)
        self.assertEqual(diff["changed_count"], 1)
        self.assertAlmostEqual(diff["sum_dps_pct"], -20.0, places=1)
        self.assertEqual(diff["empty_delta"], 2)

    def test_cli_save_compare_and_regression_gate(self) -> None:
        args = ("bench", "--suite", "base", "--filter", "peipei")
        with tempfile.TemporaryDirectory() as td:
            snap = Path(td) / "base.json"
            run_cli(*args, "--save", str(snap), "--quiet", check=True)
            data = json.loads(snap.read_text(encoding="utf8"))
            key = next(iter(data["results"]))
            data["results"][key]["dps"] *= 1.5
            snap.write_text(json.dumps(data), encoding="utf8")
            gate = run_cli(*args, "--compare", str(snap), "--max-regression-pct", "5")
            self.assertEqual(gate.returncode, 1)
            self.assertIn("门禁失败", gate.stderr)

    def test_rejects_blank_pure_template_zip_safely(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            archive = Path(td) / "empty.zip"
            with ZipFile(archive, "w") as z:
                z.writestr("scheduler.py", PLUGIN)
                z.writestr("chars/roster.py", "BEHAVIOR_REGISTRY = {}")
            proc = run_cli("bench", "--suite", "base", "--filter", "peipei", "--compare-zip", str(archive))
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn("BEHAVIOR_REGISTRY", proc.stderr)

    def test_compare_packaged_scheduler(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            archive = Path(td) / "release.zip"
            with ZipFile(archive, "w") as z:
                z.writestr("plan/scheduler.py", PLUGIN)
            proc = run_cli("bench", "--suite", "base", "--filter", "shalle", "--compare-zip", str(archive), check=True)
            self.assertIn("A/B 对比: release.zip -> src.combat.default_scheduler", proc.stdout)
            self.assertIn("shalle_abby_luruka_multiphase", proc.stdout)

    def test_compare_target_switches_between_schedulers(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            plan = Path(td) / "custom"
            plan.mkdir()
            (plan / "scheduler.py").write_text(PLUGIN, encoding="utf8")
            proc = run_cli(
                "bench",
                "--suite",
                "base",
                "--filter",
                "peipei",
                "--scheduler",
                "src.combat.default_scheduler",
                "--compare-target",
                str(plan),
                check=True,
            )
            self.assertIn("A/B 对比: custom -> src.combat.default_scheduler", proc.stdout)
            self.assertIn("共同用例=1 (变更=1)", proc.stdout)
            self.assertIn("peipei_luruka_abby_and_onfield_break", proc.stdout)
