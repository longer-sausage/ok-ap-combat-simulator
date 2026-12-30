"""Exercise the converter with a small synthetic export, independent of any game files."""

import json
import tempfile
import unittest
from pathlib import Path
from zipfile import ZipFile

from ok_ap_combat_simulator.build_data import TABLE_VERSION, CombatExport, build
from ok_ap_combat_simulator.data_cache import TABLE, DataCache
from tests.support import run_cli


class BuildDataTest(unittest.TestCase):
    def setUp(self) -> None:
        self.work = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.archive = self.work / "example.zip"
        self.configs = self.work / "config"
        self.configs.mkdir()
        with ZipFile(self.archive, "w") as archive:
            archive.writestr("tables/hero.json", json.dumps([{"id": 123, "englishName": "Test Hero"}]))
            archive.writestr(
                "tables/element_formula.json", json.dumps([{"id": 4, "functionOutput": "source.ATK[0]*A/10000"}])
            )
            # Different column order and a second level ensure the converter uses the header.
            archive.writestr(
                "hero_skills.csv",
                "等级,技能ID,描述参数,SP消耗,冷却原值,logic.coolDownCount,logic.coolDown\n"
                "1,12312,150%|3,5,1200,2,750\n"
                "2,12312,210%|4,5,1200,2,750\n"
                "1,12301,30%,0,500,,\n"
                "1,19900212,99%,0,0,,\n",
            )
        self.config("ast_elementFormulaConfig", {"array": [{"id": 4}]})
        self.config(
            "ast_weaknessRatioConfig",
            {
                "defaultWeaknessRatio": {"unitId": 0, "collisionTypes": [0], "weaknessRatios": [1.25]},
                "weaknessRatioUnits": [],
            },
        )
        self.config(
            "ast_globalBattleConfig",
            {
                "switchStateTime": 400,
                "enterDashDuration": 0.25,
                "exitDashDuration": 0.5,
                "preInputTime": 350,
                "switchWitchTimeDuration": 0.4,
                "maximumSwitchEnergy": 3,
                "switchEnergyRecoverTime": 8.0,
                "breakBossSlowTime": 1550,
                "continuousAttackProtectTime": 200,
                "shareEnergyPercent": 0.5,
                "petShareEnergyPercent": 1.0,
                "longPressSkillCheckTime": 300,
            },
        )

    def config(self, name: str, data: dict) -> None:
        (self.configs / f"{name}.json").write_text(json.dumps(data), encoding="utf8")

    def test_synthetic_export_without_host_or_default_inputs(self) -> None:
        frames = {"testhero": {"e": {"cancel_at": 0.7}}}
        self.config(f"skill_frames_{TABLE_VERSION}", {"version": TABLE_VERSION, "heroes": frames})
        run_cli(
            "build-data",
            self.archive.name,
            self.configs.name,
            cwd=self.work,
            env={"AP_REPO_ROOT": str(self.work / "missing")},
            check=True,
        )
        output = self.work / "reports" / "replay_data.json"
        result = json.loads(output.read_text(encoding="utf8"))
        self.assertEqual(
            result["skills"]["testhero"]["e"],
            {"id": 12312, "cd": 0.75, "charges": 2, "cost": 5, "levels": {"1": [150, None], "2": [210, None]}},
        )
        self.assertEqual(result["skills"]["testhero"]["normal"]["cd"], 0.5)
        self.assertEqual(result["weakness"], {"0": {"0": 1.25}})
        self.assertEqual(result["long_press"], 0.3)
        self.assertEqual(result["timings"]["switch_state"], 0.4)
        self.assertEqual(result["skill_frames"], frames)
        self.assertEqual(result["switch_frames"], {})

    def test_offline_import_requires_both_paths(self) -> None:
        proc = run_cli("build-data", cwd=self.work)
        self.assertEqual(proc.returncode, 2)
        self.assertIn("archive.zip", proc.stderr)
        self.assertIn("configs_dir", proc.stderr)
        self.assertFalse((self.work / "reports").exists())

    def test_missing_local_data_reports_how_to_provide_it(self) -> None:
        proc = run_cli("build-data", "absent.zip", self.configs.name, cwd=self.work)
        self.assertEqual(proc.returncode, 2)
        self.assertIn("build-data <archive.zip> <configs_dir>", proc.stderr)
        self.assertNotIn("Traceback", proc.stderr)
        self.assertFalse((self.work / "reports").exists())

    def test_check_reports_drift_without_writing(self) -> None:
        # This synthetic export must never trigger a download of the live game tables.
        reference = build(self.archive, self.configs) | {"skills": {}}
        cache = DataCache(self.work / "reference", reference["version"], reference["unity_version"])
        cache.store(reference)
        cache.select(True)
        proc = run_cli(
            "build-data",
            self.archive.name,
            self.configs.name,
            "--check",
            cwd=self.work,
            env={"AP_SIM_CACHE_DIR": str(cache.root), "AP_REPO_ROOT": str(self.work / "absent")},
        )
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertIn("skills", proc.stderr)
        self.assertEqual(cache.read(TABLE), reference)
        self.assertFalse((self.work / "reports").exists())

    def test_mismatched_inputs_do_not_replace_an_existing_output(self) -> None:
        self.config("ast_elementFormulaConfig", {"array": [{"id": 5}]})
        dest = self.work / "previous.json"
        dest.write_text("{}", encoding="utf8")
        proc = run_cli("build-data", self.archive.name, self.configs.name, "--output", dest.name, cwd=self.work)
        self.assertEqual(proc.returncode, 2)
        self.assertIn("公式 ID", proc.stderr)
        self.assertEqual(dest.read_text(encoding="utf8"), "{}")

    def test_mismatched_frame_version_is_rejected(self) -> None:
        self.config(f"switch_frames_{TABLE_VERSION}", {"version": TABLE_VERSION - 1, "heroes": {}})
        with self.assertRaisesRegex(ValueError, "帧数据版本"):
            build(self.archive, self.configs)

    def test_export_round_trip_preserves_versions_and_rejects_mixed_files(self) -> None:
        configs = {p.stem: json.loads(p.read_bytes()) for p in self.configs.glob("*.json")}
        for kind in ("switch", "skill"):
            configs[f"{kind}_frames_123"] = {"version": 123, "fps": 60, "heroes": {"testhero": {}}}
        rows = [
            {
                "技能ID": 12312,
                "等级": 1,
                "冷却原值": 500,
                "SP消耗": 3,
                "描述参数": "20%",
                "logic.coolDown": 0,
                "logic.coolDownCount": 0,
            }
        ]
        export = CombatExport(
            123,
            122,
            [{"id": 123, "englishName": "Test Hero"}],
            [{"id": 4, "functionOutput": "source.ATK[0]*A/10000"}],
            rows,
            configs,
        )
        out = self.work / "fresh"
        export.write(out)
        files = (out / "combat_123.zip", out / "configs")
        replay = build(*files)
        self.assertEqual(replay, export.replay_data())
        self.assertEqual((replay["version"], replay["unity_version"]), (123, 122))
        self.assertEqual(replay["skills"]["testhero"]["e"]["cd"], 0.0)
        (files[1] / "skill_frames_123.json").write_text("{}", encoding="utf8")
        with self.assertRaisesRegex(ValueError, "同一次导出"):
            build(*files)
