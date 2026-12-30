"""通用调度器加载与扩展仿真语义（SENT / 多层充能 / 零耗时步）回归测试。"""

from __future__ import annotations

import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from zipfile import ZipFile

import ok_ap_combat_simulator as sim
from ok_ap_combat_simulator import load_scheduler
from ok_ap_combat_simulator.host import resolve_repo_root
from tests.host import SkillCastResult


class GenericSimulatorTest(unittest.TestCase):
    def test_module_class_spec(self) -> None:
        loaded = load_scheduler("src.combat.default_scheduler.scheduler:DefaultScheduler")
        self.assertEqual(loaded.scheduler_cls.__name__, "DefaultScheduler")
        with self.assertRaisesRegex(TypeError, "InvalidScheduler"):
            load_scheduler("src.combat.default_scheduler", scheduler_class="InvalidScheduler")

    def test_zip_namespace_and_vision_keys_are_local_to_the_loaded_scheduler(self) -> None:
        builtin = load_scheduler("src.combat.default_scheduler")
        before = sys.path.copy()
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "plan.zip"
            with ZipFile(path, "w") as archive:
                archive.writestr("common.py", "from src.combat.default_scheduler import DefaultScheduler")
                archive.writestr(
                    "scheduler.py",
                    "from .common import DefaultScheduler\nclass Custom(DefaultScheduler):\n    use_character_actions = False",
                )
                archive.writestr("vision/ruby_ammo.py", "RUBY_AMMO_SNAPSHOT_KEY = 'custom.ammo'")
            with load_scheduler(f"{path}:Custom") as external:
                self.assertEqual(external.scheduler_cls.__name__, "Custom")
                self.assertEqual(external.vision_keys["Ruby"], "custom.ammo")
                self.assertNotEqual(builtin.vision_keys["Ruby"], external.vision_keys["Ruby"])
                module = external.scheduler_cls.__module__
                extracted = Path(sys.modules[module].__file__)
                self.assertTrue(extracted.is_file())
                spec = sim.ScenarioSpec("snapshots", "", ("Ruby", "Faridah", "Luruka"))
                w1 = sim.SimWorld(spec, scheduler=builtin)
                w2 = sim.SimWorld(spec, scheduler=external)
                self.assertNotIn("custom.ammo", w1.scheduler._snapshots)
                self.assertIn("custom.ammo", w2.scheduler._snapshots)
            self.assertNotIn(module, sys.modules)
            self.assertFalse(extracted.exists())
            self.assertEqual(before, sys.path)

    def test_import_errors_inside_plugin_are_not_silently_ignored(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            path = Path(td)
            (path / "scheduler.py").write_text("from src.combat.default_scheduler import DefaultScheduler")
            (path / "meta.py").write_text("import missing_test_scheduler_dependency")
            before = {name for name in sys.modules if name.startswith("_ap_sim_")}
            with self.assertRaisesRegex(ModuleNotFoundError, "missing_test_scheduler_dependency"):
                load_scheduler(path)
            self.assertEqual(before, {name for name in sys.modules if name.startswith("_ap_sim_")})

    def test_builtin_module_and_directory_resolve_to_the_same_class(self) -> None:
        repo_root = resolve_repo_root()
        ev = load_scheduler("src.combat.default_scheduler", repo_root=repo_root)
        self.assertEqual(ev.scheduler_cls.__name__, "DefaultScheduler")

        ev_dir = load_scheduler(str(repo_root / "src" / "combat" / "default_scheduler"), repo_root=repo_root)
        self.assertIs(ev_dir.scheduler_cls, ev.scheduler_cls)

    def test_runs_loaded_default_scheduler_with_character_axis(self) -> None:
        loaded = load_scheduler("src.combat.default_scheduler")
        spec = sim.ScenarioSpec(
            name="default_sched_smoke",
            description="",
            team=("Peipei", "Luruka", "Abby"),
            duration=8.0,
            max_steps=400,
        )
        res = sim.SimWorld(spec, scheduler=loaded).run()
        self.assertEqual(res["axis"], "PeipeiTeamAxis")
        self.assertGreater(res["damage"]["total"], 0)

    def test_unconfirmed_skill_once_returns_sent_without_casting_resources(self) -> None:
        spec = sim.ScenarioSpec(
            name="peipei_sent",
            description="",
            team=("Peipei", "Luruka", "Abby"),
            duration=5.0,
            unconfirmed_skill_once=(("Peipei", "e", 1), ("Peipei", "r", 1)),
        )
        world = sim.SimWorld(spec)
        char = world.combat.chars[0]
        self.assertIs(char.cast_skill_once("e"), SkillCastResult.SENT)
        self.assertFalse(world.resources.active("enhanced"))
        self.assertIs(char.cast_skill_once("r"), SkillCastResult.SENT)
        self.assertEqual(world.skill_casts["Peipei"]["e"], 0)
        self.assertEqual(world.skill_casts["Peipei"]["r"], 0)

    def test_partial_charge_returns_sent_only_while_charges_remain(self) -> None:
        spec = sim.ScenarioSpec(
            name="luruka_partial_charge",
            description="",
            team=("Luruka", "Abby"),
            duration=10.0,
            partial_charge_returns_sent=True,
        )
        world = sim.SimWorld(spec)
        luruka = world.combat.chars[0]
        self.assertEqual(world.resources.charges("Luruka"), 2)
        self.assertIs(luruka.cast_skill_once("e"), SkillCastResult.SENT)
        self.assertEqual(world.resources.charges("Luruka"), 1)
        self.assertIs(luruka.cast_skill_once("e"), SkillCastResult.CONFIRMED)
        self.assertEqual(world.resources.charges("Luruka"), 0)

    def test_zero_step_advance_does_not_inflate_clock_for_bookkeeping_steps(self) -> None:
        base = next(s for s in sim.build_scenarios() if s.name == "morwyn_mitty_starborn_quickswap")
        res = sim.SimWorld(replace(base, duration=10.0, zero_step_advance=0.0)).run()
        self.assertGreater(res["summary"]["duration"], 9.9)
        self.assertGreater(res["damage"]["total"], 0)
