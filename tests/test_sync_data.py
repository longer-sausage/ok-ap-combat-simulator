"""Offline tests for the resource adapter, version selection and safe publication."""

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from ok_ap_combat_simulator import sync_data
from ok_ap_combat_simulator.extract_data import game_resources, skill_rows
from ok_ap_combat_simulator.game_data import current_data, runtime_data, timings
from ok_ap_combat_simulator.host import resolve_repo_root
from tests.support import run_cli


class ResourceAdapterTests(unittest.TestCase):
    def test_join_battle_ids_levels_and_logic(self):
        tables = {
            "hero_battle_info": [{"skillSystem": "101|112"}, {"skillSystem": "112"}, {"skillSystem": ""}],
            "skillsub_logic": [{"skillId": 999, "coolDown": 0, "coolDownCount": 2}],
            "skill_level": [
                {"skillId": 888},
                *[
                    {
                        "skillId": sid,
                        "subSkillId": 999,
                        "level": level,
                        "coolDown": 9000,
                        "spCost": 6,
                        "value": "150%|3",
                    }
                    for sid, level in [(101, 1), (112, 1), (112, 2)]
                ],
            ],
        }
        archive = SimpleNamespace(get_table=lambda name: SimpleNamespace(rows=tables[name]))
        rows = skill_rows(archive)
        self.assertEqual([(row["技能ID"], row["等级"]) for row in rows], [(101, 1), (112, 1), (112, 2)])
        self.assertEqual(rows[1]["logic.coolDownCount"], 2)
        self.assertEqual(rows[1]["logic.coolDown"], 0)
        tables["skillsub_logic"].clear()
        with self.assertRaisesRegex(ValueError, "999"):
            skill_rows(archive)

    def test_pinned_and_custom_versions_require_no_network(self):
        host = resolve_repo_root()
        pinned = game_resources(host, None, None, None)
        self.assertEqual(pinned.version, pinned.release.version)
        self.assertEqual(pinned.texture_version, pinned.release.texture_version)
        explicit = game_resources(host, "501:303", None, None)
        self.assertEqual((explicit.version, explicit.texture_version), ("501", "303"))
        unified = game_resources(host, "501", None, None)
        self.assertEqual((unified.version, unified.texture_version), ("501", "501"))
        with self.assertRaises(ValueError):
            game_resources(host, "501:abc", None, None)

    def test_install_manifest_uses_cn_and_checks_matching_table_versions(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            for package, version in [("raw_base_package", 60), ("raw_streaming_package", 60), ("default_package", 59)]:
                folder = root / "AzurPromilia_Data" / ".res" / package / "ManifestFiles"
                folder.mkdir(parents=True)
                (folder / f"00_{package}_{version}.bytes").touch()
            resource = game_resources(None, None, root, root / "cache")
            self.assertEqual((resource.version, resource.texture_version), ("60", "59"))
            self.assertFalse((root / "cache").exists())
            (root / "AzurPromilia_Data/.res/raw_base_package/ManifestFiles/00_raw_base_package_61.bytes").touch()
            with self.assertRaisesRegex(ValueError, "不一致"):
                game_resources(None, None, root, None)


class SyncDataTests(unittest.TestCase):
    def test_recording_uses_candidate_even_after_a_previous_replay(self):
        old = runtime_data()
        new = old | {"version": 1, "timings": {"switch_state": 0.8}}

        def record(scheduler):
            self.assertIs(current_data(), new)
            self.assertEqual(timings()["switch_state"], 0.8)
            return {"scenarios": {}}

        with patch.object(sync_data.golden, "run_all_scenarios", side_effect=record):
            results = sync_data.generate(new, None)
        self.assertIs(current_data(), old)
        self.assertEqual(results["replay_data.json"]["version"], 1)

    def test_incomplete_roster_and_frames_rejected_before_recording(self):
        original = runtime_data()
        for key in ("skills", "skill_frames", "switch_frames"):
            with self.subTest(key=key), self.assertRaises(ValueError):
                sync_data.generate(original | {key: {}}, None)

    def test_both_files_restored_if_second_replace_fails(self):
        with tempfile.TemporaryDirectory() as td:
            directory = Path(td)
            a, b = directory / "one.json", directory / "two.json"
            a.write_text("one", encoding="utf8")
            b.write_text("two", encoding="utf8")
            replace = Path.replace

            def fail_second(source, target):
                if target == b:
                    raise PermissionError("file in use")
                return replace(source, target)

            with patch.object(Path, "replace", fail_second), self.assertRaises(PermissionError):
                sync_data.publish(directory, {a.name: {"x": 1}, b.name: {"y": 2}})
            self.assertEqual(a.read_text(encoding="utf8"), "one")
            self.assertEqual(b.read_text(encoding="utf8"), "two")
            self.assertEqual(set(directory.iterdir()), {a, b})

    def test_help_needs_no_checkout_and_does_not_create_data(self):
        with tempfile.TemporaryDirectory() as td:
            command = run_cli("sync-data", "--help", cwd=Path(td), env={"AP_REPO_ROOT": "missing"}, check=True)
            self.assertIn("--install", command.stdout)
            self.assertEqual(list(Path(td).iterdir()), [])

    def test_existing_local_exports_are_never_replaced(self):
        with tempfile.TemporaryDirectory() as td:
            original = Path(td) / "raw.zip"
            original.write_bytes(b"unchanged")
            proc = run_cli("sync-data", "--raw-dir", td, cwd=Path(td))
            self.assertEqual(proc.returncode, 2)
            self.assertIn("避免覆盖", proc.stderr)
            self.assertEqual(original.read_bytes(), b"unchanged")
            self.assertFalse((Path(td) / "reports").exists())
