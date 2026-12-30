"""Cache behavior is testable with synthetic inputs and without any game resources."""

import json
import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import Mock, patch

from ok_ap_combat_simulator import game_data, golden
from ok_ap_combat_simulator.data_cache import GOLDEN, TABLE, DataCache, active_cache
from tests.support import run_cli


class DataCacheTests(unittest.TestCase):
    def setUp(self):
        # On Windows TEMP may use an 8.3 alias. Match cache_root's canonical path.
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.cache = DataCache(self.root, 91, 89)
        self.data = {"version": 91, "unity_version": 89, "skills": {"example": {}}}

    def test_first_read_builds_once_and_fresh_process_can_read_without_extraction(self):
        make = Mock(return_value=self.data)
        self.assertEqual(self.cache.load(make), self.data)
        self.assertEqual(DataCache(self.root, 91, 89).load(make), self.data)
        make.assert_called_once_with()
        self.cache.select(True)
        with (
            patch.dict(os.environ, {"AP_SIM_CACHE_DIR": str(self.root), "AP_REPO_ROOT": "absent"}),
            patch("ok_ap_combat_simulator.extract_data.extract", side_effect=AssertionError("unexpected extraction")),
        ):
            self.assertEqual(game_data.runtime_data.__wrapped__(), self.data)

    def test_mismatched_digest_or_broken_metadata_triggers_rebuild(self):
        self.cache.store(self.data)
        path = self.cache.directory / TABLE
        path.write_text(json.dumps(self.data | {"skills": {}}), encoding="utf8")
        builder = Mock(return_value=self.data)
        self.assertEqual(self.cache.load(builder), self.data)
        (self.cache.directory / "manifest.json").write_bytes(b"{")
        self.assertEqual(self.cache.load(builder), self.data)
        self.assertEqual(builder.call_count, 2)
        self.assertEqual(self.cache.read(TABLE), self.data)

    def test_each_release_and_cache_schema_is_separate(self):
        self.cache.store(self.data)
        self.assertIsNone(DataCache(self.root, 91, 90).read(TABLE))
        self.assertIsNone(DataCache(self.root, 92, 89).read(TABLE))
        with patch("ok_ap_combat_simulator.data_cache.CACHE_SCHEMA", 99):
            self.assertIsNone(self.cache.read(TABLE))
        with self.assertRaisesRegex(ValueError, "目标版本"):
            self.cache.store(self.data | {"version": 92})
        self.assertEqual(self.cache.read(TABLE), self.data)

    def test_concurrent_readers_share_a_single_rebuild(self):
        builder = Mock(return_value=self.data)
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(lambda _: self.cache.load(builder), range(4)))
        self.assertEqual(results, [self.data] * 4)
        builder.assert_called_once_with()

    def test_unavailable_sources_do_not_poison_next_retry(self):
        with self.assertRaisesRegex(RuntimeError, "unavailable"):
            self.cache.load(Mock(side_effect=RuntimeError("unavailable")))
        self.assertIsNone(self.cache.read(TABLE))
        self.assertEqual(self.cache.load(lambda: self.data), self.data)

    def test_identical_rebuild_preserves_baseline_and_changed_data_invalidates_it(self):
        baseline = {"schema_version": 4, "scenarios": {}}
        self.cache.store(self.data, baseline)
        (self.cache.directory / TABLE).unlink()
        self.cache.load(lambda: self.data)
        self.assertEqual(self.cache.read(GOLDEN), baseline)
        self.cache.store(self.data | {"skills": {"other": {}}})
        self.assertIsNone(self.cache.read(GOLDEN))

    def test_explicit_version_can_be_activated_and_reset_to_the_host_pin(self):
        with patch.dict(os.environ, {"AP_SIM_CACHE_DIR": str(self.root)}):
            pinned = active_cache()
            other = DataCache(self.root, pinned.version + 1, pinned.unity_version)
            other.select(True)
            self.assertEqual(active_cache(), other)
            other.select(False)
            self.assertEqual(active_cache(), pinned)

    def test_cold_verification_cannot_approve_an_unchecked_trace(self):
        version, unity = golden._REFERENCE_RELEASE
        target = DataCache(self.root, version, unity)
        data = {"version": version, "unity_version": unity}
        candidate = {"schema_version": golden.TRACE_SCHEMA_VERSION, "scenarios": {}}
        target.store(data)
        with patch.dict(os.environ, {"AP_SIM_CACHE_DIR": str(self.root)}), game_data.use_candidate(data):
            self.assertTrue(golden.compare_golden(candidate))
            self.assertIsNone(target.read(GOLDEN))

    def test_cli_help_does_not_create_any_cache(self):
        proc = run_cli(
            "replay",
            "--help",
            cwd=self.root,
            env={"AP_SIM_CACHE_DIR": str(self.root / "empty"), "AP_REPO_ROOT": "missing"},
            check=True,
        )
        self.assertIn("--verify", proc.stdout)
        self.assertFalse((self.root / "empty").exists())
