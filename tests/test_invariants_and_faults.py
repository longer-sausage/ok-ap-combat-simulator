"""不变量检查器、Seed 故障注入蒙特卡洛与帧序列抖动回放测试。"""

from __future__ import annotations

import unittest
from unittest.mock import patch

import ok_ap_combat_simulator as sim
from ok_ap_combat_simulator import fault_injection as fi
from ok_ap_combat_simulator import frame_replay as fr
from ok_ap_combat_simulator import invariants
from tests.host import VISION_KEYS, BossState


class InvariantsAndFaultsTest(unittest.TestCase):
    def test_invariants_pass_across_base_scenarios_and_detect_impure_condition(self) -> None:
        for spec in sim.build_scenarios():
            with self.subTest(scenario=spec.name):
                world = sim.SimWorld(spec)
                res = world.run()
                self.assertEqual(invariants.check_trace_invariants(res), [])
                self.assertEqual(invariants.check_no_stale_break_r_locks(world.scheduler), [])

        # 自检灵敏度：人为向 Chiyo 的 _broken_stays 条件注入副作用时必须被捕获
        spec = next(s for s in sim.build_scenarios() if s.team[0] == "MinamotoChiyo")
        world = sim.SimWorld(spec)
        world.scheduler._opening = False
        axis = world.scheduler.axes.axes[0]
        core = axis._chiyo
        core._broken_stays = 1
        # 先验证修复后的真实条件是纯函数（无副作用）
        pure_vio = invariants.check_pure_conditions(world.scheduler, events=(core.ROTATION_DONE,))
        self.assertEqual([v for v in pure_vio if "core_to_" in v.context.get("label", "")], [])
        # 再注入一次副作用，确认检查器能报警
        orig = axis._can_chiyo_stay_broken

        def impure() -> bool:
            core._broken_stays = 0
            return orig()

        with patch.object(axis, "_can_chiyo_stay_broken", side_effect=impure):
            caught = invariants.check_pure_conditions(world.scheduler, events=(core.ROTATION_DONE,))
        self.assertTrue(any(v.kind == "impure_condition" for v in caught))

    def test_stale_break_r_lock_detector_passes_after_queue_clear(self) -> None:
        for team, ally_idx in (
            (("MinamotoChiyo", "Cathbelle", "Luruka"), 2),
            (("Peipei", "Luruka", "Abby"), 2),
        ):
            with self.subTest(team=team):
                spec = sim.ScenarioSpec(name="stale_lock", description="", team=team, duration=10.0)
                world = sim.SimWorld(spec)
                world.scheduler._opening = False
                ally = world.combat.chars[ally_idx]
                ally_b = world.scheduler.behavior_for(ally)
                world.combat.switch_to(ally)
                world.combat.state.boss = BossState(present=True, broken=True)
                with patch.object(ally_b, "skill_ready", return_value=True):
                    world.combat.emit("boss.broken")
                    world.scheduler.process_events()
                world.scheduler.clear_actions()
                self.assertEqual(invariants.check_no_stale_break_r_locks(world.scheduler), [])

    def test_fault_injection_monte_carlo_is_deterministic_and_violation_free(self) -> None:
        profile = fi.FaultProfile(
            seed=123,
            swallow_prob=0.12,
            delayed_cd_prob=0.20,
            jitter_vision_prob=0.10,
            attack_fail_prob=0.08,
            mid_switch_event_prob=0.15,
        )
        # 覆盖所有基础场景，不再只测单个固定场景
        for spec in sim.build_scenarios():
            with self.subTest(scenario=spec.name):
                short_spec = sim.ScenarioSpec(**{**spec.__dict__, "duration": min(spec.duration, 18.0)})
                r1 = fi.run_monte_carlo(short_spec, profile, runs=3)
                self.assertEqual(r1["errors"], [])
                self.assertEqual(r1["violations"], [])
                self.assertLessEqual(r1["dps"]["min"], r1["dps"]["p50"])
                self.assertLessEqual(r1["dps"]["p50"], r1["dps"]["max"])

        # 确定性复现检查
        sample = next(s for s in sim.build_scenarios() if s.name == "peipei_luruka_abby_and_onfield_break")
        r1 = fi.run_monte_carlo(sample, profile, runs=4)
        r2 = fi.run_monte_carlo(sample, profile, runs=4)
        self.assertEqual(r1, r2)
        self.assertGreater(r1["fault_stats"]["swallowed"] + r1["fault_stats"]["delayed_sent"], 0)
        self.assertGreater(r1["fault_stats"]["attack_failed"], 0)

    def test_frame_replay_never_emits_inputs_when_hud_hidden_or_blank(self) -> None:
        frames = (
            fr.FrameStep(dt=0.06, hud_visible=True, current_index=0, skill_ready={"q": True, "e": True, "r": False}),
            fr.FrameStep(dt=0.10, is_blank=True, hud_visible=False, boss_broken=True),
            fr.FrameStep(dt=0.10, hud_visible=False, current_index=1, flash_color="yellow"),
            fr.FrameStep(
                dt=0.10,
                hud_visible=True,
                current_index=0,
                snapshots={VISION_KEYS["MinamotoChiyo"]: None},
            ),
            fr.FrameStep(
                dt=0.10,
                hud_visible=True,
                current_index=0,
                boss_broken=True,
                snapshots={VISION_KEYS["MinamotoChiyo"]: 4},
            ),
        )
        res = fr.replay_frame_sequence(("MinamotoChiyo", "Cathbelle", "Luruka"), frames)
        self.assertEqual(res.errors, ())
        self.assertEqual(res.inputs_during_hidden_hud, ())
        self.assertGreater(len(res.inputs), 0)
