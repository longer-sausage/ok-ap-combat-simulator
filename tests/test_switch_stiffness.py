"""切人僵直、全局切人锁、分角色入场技取消帧与退场 Buff 延迟的单元测试。"""

from __future__ import annotations

import random
import unittest
from unittest.mock import patch

import ok_ap_combat_simulator as sim
from ok_ap_combat_simulator import benchmark as bench
from ok_ap_combat_simulator import fault_injection as fi
from ok_ap_combat_simulator import invariants
from ok_ap_combat_simulator.game_data import runtime_data, skill_frame, switch_frame
from ok_ap_combat_simulator.suites import build_suite
from ok_ap_combat_simulator.trace import extract_empty_visits
from tests.host import SkillCastResult


class SwitchStiffnessTest(unittest.TestCase):
    def test_knockout_variants_preserve_events_and_report_only_actual_blocks(self) -> None:
        from src.combat.combat_events import PreemptBlockedError

        spec = sim.ScenarioSpec(
            name="cover",
            description="",
            team=("Metsa", "Ruby", "Mitty"),
            duration=10,
            timeline=(sim.ScriptedEvent(1, "boss_broken"),),
        )
        variants = fi.knockout_variants(spec)
        self.assertEqual(len(variants), 3)
        for i, variant in enumerate(variants):
            with self.subTest(index=i):
                world = fi.FaultInjectedSimWorld(variant, fi.FaultProfile(), rng=random.Random(42))
                target = world.combat.chars[i]
                world.advance(2.0)
                self.assertTrue(world.combat.state.boss.broken)
                with self.assertRaises(PreemptBlockedError):
                    world.combat.switch_to(target)
                self.assertEqual(world.fault_stats["knockout_blocked"], 1)
                self.assertEqual(world.fault_stats["switch_stiff_swallowed"], 0)
                world.advance(4.0)
                self.assertIs(world.combat.switch_to(target), target)
                result = {"team": spec.team, "trace": world.trace, "summary": {"duration": world.now}}
                self.assertEqual(invariants.check_trace_invariants(result), [])
                world.trace.insert(3, {"t": 2, "kind": "normal", "char": target.char_name})
                violations = invariants.check_trace_invariants(result)
                self.assertEqual([v.kind for v in violations], ["knocked_out_action"])

    def test_observed_replacement_stops_combo_and_unreleased_heavy(self) -> None:
        spec = sim.ScenarioSpec(
            name="forced_replacement",
            description="",
            team=("Ruby", "Mitty", "Starborn"),
            timeline=(
                sim.ScriptedEvent(0.1, "external_switch", {"slot": 2}),
                sim.ScriptedEvent(0.1, "knockout", {"slot": 0}),
            ),
        )
        world = sim.SimWorld(spec)
        actor = world.combat.chars[0]
        self.assertFalse(world.do_normal(actor, count=4, interval=0.2))
        self.assertEqual(world.action_counts[actor.char_name]["normal"], 1)
        self.assertEqual(world.trace[0]["detail"]["count"], 1)
        self.assertFalse(world.do_simple(actor, "dodge", 0.1))
        self.assertIs(world.do_cast_skill(actor, "e", once=True), SkillCastResult.NOT_SENT)
        world = sim.SimWorld(spec)
        with patch.object(world.resources, "hold") as release:
            self.assertFalse(world.do_hold(world.combat.chars[0], duration=1, settle=0.2))
            release.assert_not_called()

    def test_rapid_reentry_does_not_resume_previous_actions(self) -> None:
        spec = sim.ScenarioSpec(
            name="reentry",
            description="",
            team=("Ruby", "Mitty", "Starborn"),
            timeline=(
                sim.ScriptedEvent(0.1, "external_switch", {"slot": 2}),
                sim.ScriptedEvent(0.1, "knockout", {"slot": 0}),
                sim.ScriptedEvent(0.5, "revive", {"slot": 0}),
                sim.ScriptedEvent(0.6, "external_switch", {"slot": 0}),
            ),
        )
        world = sim.SimWorld(spec)
        actor = world.combat.chars[0]
        with patch.object(world.resources, "hold") as release:
            self.assertFalse(world.do_hold(actor, duration=1, settle=0.2))
            release.assert_not_called()
        self.assertTrue(world.do_normal(actor, count=1, interval=0.2))
        world = sim.SimWorld(spec)
        self.assertFalse(world.do_normal(world.combat.chars[0], count=3, interval=0.8))
        self.assertEqual(world.action_counts["Ruby"]["normal"], 1)
        world = sim.SimWorld(spec)
        world._switch_stiff_until = 0.8
        self.assertIs(world.do_cast_skill(world.combat.chars[0], "e", once=True), SkillCastResult.NOT_SENT)
        self.assertFalse(world.skill_casts["Ruby"])

    def test_knockout_cancels_pending_entry_until_recovery(self) -> None:
        from src.combat.combat_events import PreemptBlockedError

        for at in (0.0, 0.05, 0.1):
            with self.subTest(at=at):
                spec = sim.ScenarioSpec(
                    name="down",
                    description="",
                    team=("Starborn", "Ruby", "Mitty"),
                    timeline=(
                        sim.ScriptedEvent(at, "knockout", {"slot": 1}),
                        sim.ScriptedEvent(2.0, "revive", {"slot": 1}),
                    ),
                )
                world = sim.SimWorld(spec)
                first, target, _ = world.combat.chars
                seen = []
                with self.assertRaises(PreemptBlockedError):
                    world.combat.switch_to(target, post_action=seen.append)
                self.assertAlmostEqual(world.now, at)
                self.assertEqual(world.switch_count, 0)
                self.assertIs(world.combat.get_current_char(), first)
                self.assertTrue(world.combat.slot_state(target).knocked_out)
                self.assertEqual(seen, [])
                world.advance(2.0 - world.now)
                self.assertFalse(world.combat.slot_state(target).knocked_out)
                world.combat.switch_to(target, post_action=seen.append)
                self.assertEqual(seen, [target])
                self.assertEqual(world.switch_count, 1)

    def test_knockout_does_not_guess_replacement_or_accept_invalid_switch(self) -> None:
        for events in (
            (sim.ScriptedEvent(0, "knockout", {"slot": 0}),),
            (sim.ScriptedEvent(0, "revive", {"slot": -1}),),
            (sim.ScriptedEvent(0, "external_switch", {"slot": -1}),),
            (sim.ScriptedEvent(0, "external_switch", {"slot": 2}),),
            (sim.ScriptedEvent(0, "knockout", {"slot": 1}), sim.ScriptedEvent(1, "external_switch", {"slot": 1})),
        ):
            with self.subTest(events=events), self.assertRaises(ValueError):
                sim.SimWorld(
                    sim.ScenarioSpec(name="bad", description="", team=("Starborn", "Peipei"), timeline=events)
                ).advance(2)

    def test_repeated_observation_of_current_slot_does_not_restart_confirmation(self) -> None:
        spec = sim.ScenarioSpec(
            name="unchanged",
            description="",
            team=("Starborn", "Morwyn", "Mitty"),
            timeline=(sim.ScriptedEvent(0.06, "external_switch", {"slot": 0}),),
        )
        world = sim.SimWorld(spec)
        world.combat.switch_to(world.combat.chars[1])
        self.assertAlmostEqual(world.now, spec.switch_duration)
        self.assertEqual(world.switch_count, 1)

    def test_external_reentry_at_confirmation_invalidates_pending_switch(self) -> None:
        spec = sim.ScenarioSpec(
            name="reentry_at_confirmation",
            description="",
            team=("Starborn", "Morwyn", "Mitty"),
            switch_duration=0.25,
            timeline=(
                sim.ScriptedEvent(0.25, "external_switch", {"slot": 2}),
                sim.ScriptedEvent(0.25, "external_switch", {"slot": 0}),
            ),
        )
        for abort in (True, False):
            with self.subTest(abort=abort):
                world = sim.SimWorld(spec)
                first, target, _ = world.combat.chars
                seen = []
                actual = world.combat.switch_to(target, post_action=seen.append, abort_on_unexpected_switch=abort)
                self.assertIs(actual, first if abort else target)
                self.assertEqual(seen, [] if abort else [target])
                self.assertAlmostEqual(world.now, 0.25 if abort else 0.50)
                self.assertEqual(world.switch_count, 0 if abort else 1)

    def test_external_change_interrupts_empty_visit_but_stays_in_rotation(self) -> None:
        spec = sim.ScenarioSpec(
            name="interrupted_visit",
            description="",
            team=("Starborn", "Ruby", "Mitty"),
            timeline=(
                sim.ScriptedEvent(0.2, "external_switch", {"slot": 2}),
                sim.ScriptedEvent(0.2, "knockout", {"slot": 1}),
                sim.ScriptedEvent(0.3, "external_switch", {"slot": 2}),
            ),
        )
        world = sim.SimWorld(spec)
        first, second, third = world.combat.chars
        world.combat.switch_to(second)
        world.advance(1.5)
        world.combat.switch_to(first)
        self.assertEqual(extract_empty_visits(world.trace), [])
        self.assertEqual(world.rotation_chars, ["Starborn", "Ruby", "Mitty", "Starborn"])
        self.assertEqual(world.switch_count, 2)
        world.combat.switch_to(third)
        self.assertEqual([entry["char"] for entry in extract_empty_visits(world.trace)], ["Starborn"])
        invalid = {"t": world.now, "kind": "world", "char": "*", "detail": {"event": "external_switch", "slot": 1}}
        result = {"team": spec.team, "trace": [*world.trace, invalid], "summary": {"duration": world.now}}
        self.assertEqual([v.kind for v in invariants.check_trace_invariants(result)], ["knocked_out_action"])

    def test_already_active_and_external_target_do_not_duplicate_entry(self) -> None:
        spec = sim.ScenarioSpec(
            name="external_target",
            description="",
            team=("Starborn", "MinamotoChiyo", "Abby"),
            timeline=(sim.ScriptedEvent(0.06, "external_switch", {"slot": 1}),),
            switch_duration=0.25,
        )
        world = sim.SimWorld(spec)
        first, target, _ = world.combat.chars
        seen = []
        with patch.object(world.resources, "switch", wraps=world.resources.switch) as settle:
            world.combat.switch_to(first, post_action=seen.append)
            self.assertEqual(world.now, 0)
            self.assertIs(world.combat.switch_to(target, post_action=seen.append), target)
            settle.assert_called_once_with(first.char_name, target.char_name)
        self.assertEqual(seen, [first, target])
        self.assertAlmostEqual(world.now, 0.06)
        self.assertEqual(world.switch_count, 0)

    def test_unexpected_slot_during_switch_respects_caller_and_observed_owner(self) -> None:
        spec = sim.ScenarioSpec(
            name="interrupted",
            description="",
            team=("Shalle", "Luruka", "Abby"),
            timeline=(sim.ScriptedEvent(0.08, "external_switch", {"slot": 2}),),
            switch_duration=0.25,
        )
        for abort in (True, False):
            with self.subTest(abort=abort):
                world = sim.SimWorld(spec)
                _, target, other = world.combat.chars
                seen = []
                result = world.combat.switch_to(target, post_action=seen.append, abort_on_unexpected_switch=abort)
                self.assertIs(result, other if abort else target)
                self.assertEqual(seen, [] if abort else [target])
                self.assertAlmostEqual(world.now, 0.08 if abort else 0.33)
                self.assertEqual(world.switch_count, 0 if abort else 1)
                if not abort:
                    self.assertEqual(world.trace[-1]["detail"]["from"], other.char_name)

    def test_target_blocked_before_confirmation_waits_and_rechecks(self) -> None:
        spec = sim.ScenarioSpec(
            name="blocked",
            description="",
            team=("Peipei", "Luruka", "Starborn"),
            timeline=(
                sim.ScriptedEvent(0.05, "block_switch", {"slot": 1, "duration": 0.5}),
                sim.ScriptedEvent(0.25, "block_switch", {"slot": 1, "duration": 0.6}),
            ),
        )
        world = sim.SimWorld(spec)
        world.combat.switch_to(world.combat.chars[1])
        self.assertAlmostEqual(world.now, 0.95)
        self.assertEqual(world.switch_count, 1)
        self.assertAlmostEqual(world.field_time["Peipei"], 0.95)

    def test_switch_losses_delay_confirmation_without_double_settlement(self) -> None:
        spec = sim.ScenarioSpec(name="lost", description="", team=("Mitty", "Ruby", "Starborn"))
        profile = fi.FaultProfile(switch_swallow_prob=0.5, jitter_vision_prob=0)
        rng = random.Random(1)
        world = fi.FaultInjectedSimWorld(spec, profile, rng=rng)
        target = world.combat.chars[1]
        seen = []
        with patch.object(rng, "random", side_effect=[0.1, 0.2, 0.8]):
            world.combat.switch_to(target, post_action=seen.append)
        self.assertEqual(world.fault_stats["switch_swallowed"], 2)
        self.assertEqual(world.switch_count, 1)
        self.assertAlmostEqual(world.now, 2 * world.combat.switch_key_interval + spec.switch_duration)
        self.assertEqual(seen, [target])

    def test_permanent_switch_loss_times_out_and_preserves_diagnostics(self) -> None:
        from src.combat.combat import SwitchTimeoutException

        spec = sim.build_scenarios()[0]
        profile = fi.FaultProfile(switch_swallow_prob=1)
        world = fi.FaultInjectedSimWorld(spec, profile, rng=random.Random(9))
        world.combat.switch_key_interval = 0
        first, target, _ = world.combat.chars
        seen = []
        with self.assertRaises(SwitchTimeoutException):
            world.combat.switch_to(target, post_action=seen.append)
        self.assertAlmostEqual(world.now, world.combat.switch_char_time_out)
        self.assertIs(world.combat.get_current_char(), first)
        self.assertEqual(world.switch_count, 0)
        self.assertEqual(seen, [])
        self.assertEqual(world.trace[-1]["kind"], "switch_timeout")
        report = fi.run_monte_carlo(spec, profile, runs=1)
        self.assertIn("SwitchTimeoutException", report["errors"][0])
        self.assertGreater(report["fault_stats"]["switch_swallowed"], 0)

    def test_replay_data_contains_timings_and_switch_frames(self) -> None:
        data = runtime_data()
        timings = data["timings"]
        self.assertAlmostEqual(timings["switch_state"], 0.4, places=3)
        self.assertAlmostEqual(timings["enter_dash"], 0.25, places=3)
        self.assertAlmostEqual(timings["pre_input"], 0.35, places=3)
        self.assertGreaterEqual(len(data.get("switch_frames", {})), 20)
        self.assertEqual(switch_frame("Morwyn", "entry")["cancel_at_f"], 104)
        self.assertEqual(switch_frame("Ruby", "entry")["cancel_at_f"], 74)
        self.assertEqual(switch_frame("Starborn", "exit")["effect_at_f"], 44)

    def test_swallow_mode_swallows_action_during_stiffness_without_spending_resources(self) -> None:
        spec = sim.ScenarioSpec(
            name="stiff_swallow",
            description="",
            team=("Morwyn", "Mitty", "Starborn"),
            duration=10.0,
            switch_duration=0.25,
            switch_stiffness=0.20,
            switch_stiffness_mode="swallow",
            switch_global_lock=0.40,
        )
        world = sim.SimWorld(spec)
        mitty = world.combat.chars[1]
        world.combat.switch_to(mitty)
        self.assertAlmostEqual(world.now, 0.25, places=4)
        # 刚切完处于 0.20s 僵直窗口：全局切人锁对所有队员生效
        self.assertTrue(world.combat.on_switch_cooldown(world.combat.chars[2]))
        self.assertAlmostEqual(world.combat.switch_cooldown_remaining(world.combat.chars[2]), 0.40, places=4)

        charges_before = world.resources.charges("Mitty")
        res = world.do_cast_skill(mitty, "e", once=True)
        self.assertIs(res, SkillCastResult.NOT_SENT)
        self.assertEqual(world.switch_stiff_swallows, 1)
        self.assertEqual(world.resources.charges("Mitty"), charges_before)

        # 推进完剩余僵直后可以正常施放
        world.advance(0.20)
        res2 = world.do_cast_skill(mitty, "e", once=True)
        self.assertIs(res2, SkillCastResult.CONFIRMED)
        self.assertEqual(world.resources.charges("Mitty"), charges_before - 1)

    def test_wait_and_pre_input_modes_advance_to_stiffness_end(self) -> None:
        # pre_input: 僵直 <= 0.35s 时自动缓冲到僵直结束；> 0.35s 时先吞键
        spec = sim.ScenarioSpec(
            name="stiff_pre_input",
            description="",
            team=("Mitty", "Morwyn", "Starborn"),
            duration=10.0,
            switch_duration=0.25,
            switch_stiffness=0.50,
            switch_stiffness_mode="pre_input",
        )
        world = sim.SimWorld(spec)
        morwyn = world.combat.chars[1]
        world.combat.switch_to(morwyn)
        # 剩余僵直 0.50s > pre_input (0.35s) -> 吞键
        self.assertIs(world.do_cast_skill(morwyn, "e", once=True), SkillCastResult.NOT_SENT)
        # 推进到剩余僵直 <= 0.35s -> 缓冲并成功释放
        world.advance(0.20)
        self.assertIs(world.do_cast_skill(morwyn, "e", once=True), SkillCastResult.CONFIRMED)
        self.assertGreaterEqual(world.now, 0.75 - 1e-6)

    def test_entry_cancel_frames_apply_only_when_entry_skill_triggers(self) -> None:
        spec = sim.with_realistic_switch(
            sim.ScenarioSpec(
                name="entry_cancel",
                description="",
                team=("Mitty", "Ruby", "Starborn"),
                duration=15.0,
            ),
            mode="wait",
            use_entry_cancel=True,
        )
        world = sim.SimWorld(spec)
        ruby = world.combat.chars[1]
        world.combat.switch_to(ruby)
        # Ruby entry cancel_at = 74/60 = 1.2333s; 减去 switch_duration(0.25s) ≈ 0.9833s
        expected_stiff = switch_frame("Ruby", "entry")["cancel_at"] - spec.switch_duration
        self.assertAlmostEqual(world._switch_stiff_until - world.now, expected_stiff, places=3)

        # 再次切出再切回（此时 Ruby 入场技处于 CD 中）-> 回落到基础切人僵直 (0.15s)
        world.advance(2.0)
        world.combat.switch_to(world.combat.chars[2])
        world.advance(2.0)
        world.combat.switch_to(ruby)
        self.assertAlmostEqual(world._switch_stiff_until - world.now, spec.switch_stiffness, places=3)

    def test_exit_buff_delay_defers_starborn_exit_atk_buff(self) -> None:
        base_spec = sim.ScenarioSpec(
            name="exit_delay",
            description="",
            team=("Starborn", "Morwyn", "Mitty"),
            duration=10.0,
            exit_buff_delay=True,
        )
        world = sim.SimWorld(base_spec)
        world.combat.switch_to(world.combat.chars[1])
        # 切完瞬间（0.10s）星临者离场加攻尚未生效（需等待 44f = 0.7333s）
        self.assertFalse(world.resources.damage.active("星临者·离场"))
        world.advance(0.80)
        self.assertTrue(world.resources.damage.active("星临者·离场"))

    def test_fault_injection_and_stress_suite_with_stiffness_have_no_violations(self) -> None:
        cases = build_suite("stress", name_filter="morwyn_mitty_starborn_quickswap__stiff", max_duration=15.0)
        self.assertEqual(len(cases), 1)
        report = bench.run_benchmark(cases)
        self.assertEqual(report["errors"], {})
        row = next(iter(report["results"].values()))
        self.assertGreater(row["dps"], 0.0)
        self.assertGreaterEqual(row["stiff_swallows"], 0)

        profile = fi.FaultProfile(
            seed=99,
            swallow_prob=0.05,
            switch_duration=0.25,
            switch_stiffness=0.15,
            switch_stiffness_mode="swallow",
            switch_global_lock=0.40,
            exit_buff_delay=True,
        )
        spec = sim.build_scenarios()[0]
        short_spec = sim.ScenarioSpec(**{**spec.__dict__, "duration": 12.0})
        mc = fi.run_monte_carlo(short_spec, profile, runs=2)
        self.assertEqual(mc["errors"], [])
        self.assertEqual(mc["violations"], [])
        self.assertIn("switch_stiff_swallowed", mc["fault_stats"])

        # 自检不变量：若同一时刻僵直吞键后又记成 skill 结算，必须被拦截
        fake_res = {
            "summary": {"duration": 5.0},
            "trace": [
                {"t": 1.0, "char": "Morwyn", "kind": "switch_stiff_swallow", "detail": {"action": "skill", "key": "e"}},
                {"t": 1.0, "char": "Morwyn", "kind": "skill_once", "detail": {"key": "e"}},
            ],
        }
        vios = invariants.check_trace_invariants(fake_res)
        self.assertTrue(any(v.kind == "stiff_swallowed_skill_settled" for v in vios))

    def test_skill_frames_and_r_cutscene_lock_use_unpacked_durations(self) -> None:
        self.assertGreaterEqual(len(runtime_data().get("skill_frames", {})), 20)
        starborn_r = skill_frame("Starborn", "r")
        self.assertAlmostEqual(starborn_r["cutscene_sec"], 1.7, places=2)
        self.assertAlmostEqual(starborn_r["cancel_at"], 2.5, places=2)

        spec = sim.ScenarioSpec(
            name="r_lock",
            description="",
            team=("Starborn", "Morwyn", "Mitty"),
            duration=15.0,
            use_skill_frames=True,
            r_cutscene_lock=True,
        )
        world = sim.SimWorld(spec)
        starborn = world.combat.chars[0]
        world.do_cast_skill(starborn, "r", once=True)
        # 放完 R 推进到解包 cancel_at = 2.5s
        self.assertAlmostEqual(world.now, starborn_r["cancel_at"], places=2)
        # 若只启用 r_cutscene_lock 但不启用 use_skill_frames，0.35s 返回时仍处于 1.7s 大招镜头切人锁中
        spec_lock_only = sim.ScenarioSpec(
            name="r_lock_only",
            description="",
            team=("Starborn", "Morwyn", "Mitty"),
            duration=15.0,
            use_skill_frames=False,
            r_cutscene_lock=True,
        )
        world2 = sim.SimWorld(spec_lock_only)
        world2.do_cast_skill(world2.combat.chars[0], "r", once=True)
        self.assertTrue(world2.combat.on_switch_cooldown(world2.combat.chars[1]))
        self.assertAlmostEqual(world2.combat.switch_cooldown_remaining(world2.combat.chars[1]), 1.7 - 0.35, places=2)

    def test_multi_hit_frames_splits_multiplier_across_hit_timestamps(self) -> None:
        spec_flat = sim.ScenarioSpec(
            name="flat_hit",
            description="",
            team=("Starborn", "Morwyn", "Mitty"),
            duration=10.0,
            multi_hit_frames=False,
        )
        spec_multi = sim.ScenarioSpec(
            name="multi_hit",
            description="",
            team=("Starborn", "Morwyn", "Mitty"),
            duration=10.0,
            multi_hit_frames=True,
        )
        w1 = sim.SimWorld(spec_flat)
        w2 = sim.SimWorld(spec_multi)
        w1.do_cast_skill(w1.combat.chars[0], "e", once=True)
        w2.do_cast_skill(w2.combat.chars[0], "e", once=True)
        w1.advance(2.0)
        w2.advance(2.0)
        # Starborn E 有 9 个解包命中帧，拆段后总伤害在无 Buff 变化时保持一致且笔数增加
        self.assertGreater(len(w2.resources.damage.hits), len(w1.resources.damage.hits))
        self.assertAlmostEqual(
            sum(h["amount"] for h in w2.resources.damage.hits),
            sum(h["amount"] for h in w1.resources.damage.hits),
            places=4,
        )

    def test_real_energy_sharing_and_dynamic_boss_break(self) -> None:
        timings = runtime_data()["timings"]
        self.assertAlmostEqual(timings["share_energy_percent"], 0.5, places=3)
        self.assertAlmostEqual(timings["pet_share_energy_percent"], 1.0, places=3)
        spec = sim.ScenarioSpec(
            name="energy_and_break",
            description="",
            team=("Morwyn", "Mitty", "Starborn"),
            duration=20.0,
            initial_energy={"Morwyn": 0.0, "Mitty": 0.0, "Starborn": 0.0},
            energy_per_second=2.0,
            real_energy_sharing=True,
            dynamic_boss_break=True,
            boss_stagger_max=40.0,
            boss_break_duration=5.0,
        )
        world = sim.SimWorld(spec)
        world.advance(2.0)
        # 前台 Morwyn 吃满 2.0*2=4.0，后台吃 50% = 2.0
        self.assertAlmostEqual(world.resources.energy["Morwyn"], 4.0, places=3)
        self.assertAlmostEqual(world.resources.energy["Mitty"], 2.0, places=3)
        # Q 技能按 petShareEnergyPercent=1.0 全队等额回复 8.0
        before_m = world.resources.energy["Mitty"]
        world.do_cast_skill(world.combat.chars[0], "q", once=True)
        self.assertGreater(world.resources.energy["Mitty"] - before_m, 8.0)

        # 连续施放 E(14) + R(22) + Q(8) = 44 >= 40 触发动态破防
        world.resources.energy["Morwyn"] = 100.0
        world.do_cast_skill(world.combat.chars[0], "e", once=True)
        world.do_cast_skill(world.combat.chars[0], "r", once=True)
        self.assertTrue(world.combat.state.boss.broken)
        self.assertEqual(world.resources.dynamic_breaks, 1)
        # 5s 破防期结束后自动恢复
        world.advance(5.2)
        self.assertFalse(world.combat.state.boss.broken)

    def test_with_realistic_combat_full_run_is_invariant_clean(self) -> None:
        base = sim.build_scenarios()[0]
        spec = sim.with_realistic_combat(base, mode="pre_input", use_entry_cancel=True, dynamic_break=True)
        spec = sim.ScenarioSpec(**{**spec.__dict__, "duration": 20.0})
        world = sim.SimWorld(spec)
        res = world.run()
        self.assertGreater(res["damage"]["dps"], 0.0)
        self.assertEqual(invariants.check_trace_invariants(res), [])
        self.assertEqual(invariants.check_no_stale_break_r_locks(world.scheduler), [])
