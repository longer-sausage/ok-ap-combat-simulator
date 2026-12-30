"""Check package resources, host selection and the installed entry point."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ok_ap_combat_simulator.golden import compare_golden
from ok_ap_combat_simulator.host import resolve_repo_root
from tests.support import run_cli

PROJECT = Path(__file__).resolve().parents[1]


class ProjectTest(unittest.TestCase):
    def test_submodule_is_the_default_and_explicit_paths_take_precedence(self) -> None:
        # Installation tests can use AP_REPO_ROOT without a checkout next to the wheel.
        project = Path(self.enterContext(tempfile.TemporaryDirectory()))
        submodule = project / "vendor" / "ok-ap"
        combat = submodule / "src" / "combat" / "combat.py"
        combat.parent.mkdir(parents=True)
        combat.touch()
        self.enterContext(patch("ok_ap_combat_simulator.host.__file__", str(project / "src" / "pkg" / "host.py")))
        with patch.dict(os.environ, {"AP_REPO_ROOT": ""}):
            self.assertTrue(resolve_repo_root().samefile(submodule))
        with patch.dict(os.environ, {"AP_REPO_ROOT": str(project / "missing")}):
            self.assertEqual(resolve_repo_root(submodule), submodule.resolve())
            with self.assertRaisesRegex(FileNotFoundError, "AP_REPO_ROOT"):
                resolve_repo_root()
        with patch.dict(os.environ, {"AP_REPO_ROOT": str(submodule)}), self.assertRaises(FileNotFoundError):
            resolve_repo_root(project / "missing")

    def test_outside_project_explicit_host_overrides_invalid_environment(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "results" / "golden.json"
            run_cli(
                "replay",
                "--repo-root",
                str(resolve_repo_root()),
                "--record",
                "--golden",
                str(out),
                cwd=Path(td),
                env={"AP_REPO_ROOT": str(Path(td) / "absent")},
                check=True,
            )
            self.assertEqual(compare_golden(json.loads(out.read_text("utf8"))), [])

    def test_help_does_not_need_a_host_or_local_files(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            env = {"AP_REPO_ROOT": str(Path(td) / "missing")}
            self.assertIn("bench", run_cli("--help", env=env, cwd=Path(td), check=True).stdout)

    def test_invalid_checkout_reports_an_actionable_error(self) -> None:
        proc = run_cli(
            "replay", "--repo-root", str(PROJECT / "missing"), env={"PYTHONIOENCODING": "", "PYTHONUTF8": "0"}
        )
        self.assertEqual(proc.returncode, 2)
        self.assertIn("未找到 OK-AP", proc.stderr)
        self.assertIn("git submodule update --init", proc.stderr)
        self.assertNotIn("Traceback", proc.stderr)

    def test_cli_honors_scheduler_environment_and_explicit_override(self) -> None:
        env = {"AP_SCHEDULER": "unavailable.local_scheduler"}
        failed = run_cli("replay", "--verify", env=env)
        self.assertEqual(failed.returncode, 2)
        self.assertIn("unavailable", failed.stderr)
        run_cli("replay", "--verify", "--scheduler", "src.combat.default_scheduler", env=env, check=True)

    def test_fault_probabilities_and_run_counts_are_validated(self) -> None:
        from ok_ap_combat_simulator import build_scenarios
        from ok_ap_combat_simulator.fault_injection import FaultProfile, run_monte_carlo

        for value in (-0.1, 1.1, float("nan")):
            with self.subTest(value=value), self.assertRaises(ValueError):
                FaultProfile(swallow_prob=value)
            with self.subTest(value=value), self.assertRaises(ValueError):
                FaultProfile(switch_swallow_prob=value)
        with self.assertRaises(ValueError):
            run_monte_carlo(build_scenarios()[0], FaultProfile(), runs=0)
