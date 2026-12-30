"""针对 PR 审查项与画面识别盲区的离线仿真回归测试。

使用子模块中的默认调度器。
"""

from __future__ import annotations

import unittest
from unittest.mock import patch

import ok_ap_combat_simulator as sim
from tests.host import BossState, SkillCastResult


class SchedulerRegressionSimTest(unittest.TestCase):
    def _make_world(self, name: str, team: tuple[str, ...], **kwargs) -> sim.SimWorld:
        spec = sim.ScenarioSpec(name=name, description="", team=team, **kwargs)
        world = sim.SimWorld(spec)
        world.scheduler._opening = False
        return world

    # ---- 1. SENT（未确认/被吞）与多层充能 ----

    def test_peipei_and_shalle_sent_do_not_create_false_windows(self) -> None:
        peipei_w = self._make_world(
            "peipei_unconfirmed",
            ("Peipei", "Luruka", "Abby"),
            duration=6.0,
            unconfirmed_skill_once=(("Peipei", "e", 1), ("Peipei", "r", 1)),
        )
        peipei_b = peipei_w.scheduler.behavior_for(peipei_w.combat.chars[0])
        peipei_b._cast_and_mark_window("e")
        self.assertFalse(peipei_b._has_enhanced_window())
        peipei_b._cast_and_mark_window("r")
        self.assertFalse(peipei_b._has_enhanced_window())
        # 第二次确认施放后才建立强化窗
        peipei_b._cast_and_mark_window("e")
        self.assertTrue(peipei_b._has_enhanced_window())

        shalle_w = self._make_world(
            "shalle_unconfirmed",
            ("Shalle", "Luruka", "Abby"),
            duration=6.0,
            unconfirmed_skill_once=(("Shalle", "e", 1), ("Shalle", "r", 1)),
        )
        shalle_b = shalle_w.scheduler.behavior_for(shalle_w.combat.chars[0])
        shalle_b.op_cast_e()
        shalle_b.op_cast_r()
        self.assertFalse(shalle_b.has_courage())
        self.assertFalse(shalle_b.has_spear_window())
        # 第二次确认施放后才授予勇毅和投枪窗
        shalle_b.op_cast_e()
        self.assertTrue(shalle_b.has_courage())
        self.assertTrue(shalle_b.has_spear_window())

    def test_luruka_two_charge_partial_cast_returns_sent_and_blocks_confirmed_buff_check(self) -> None:
        """刻画真实 HUD 行为：Luruka 2 层 E 首放返回 SENT，confirmed_remaining 目前会读到 0。"""
        w = self._make_world(
            "luruka_partial_e",
            ("MinamotoChiyo", "Cathbelle", "Luruka"),
            duration=12.0,
            partial_charge_returns_sent=True,
        )
        luruka = w.combat.chars[2]
        w.combat.switch_to(luruka)
        beh = w.scheduler.behavior_for(luruka)
        res = beh.cast_skill_once("e")
        self.assertIs(res, SkillCastResult.SENT)
        self.assertEqual(w.resources.charges("Luruka"), 1)
        # 记录当前实现的行为边界：未确认时 confirmed_remaining 为 0
        self.assertEqual(beh.confirmed_remaining(("e",), 12.0), 0.0)
        # 放空最后 1 层后才返回 CONFIRMED，此时才会登记确认时间
        res2 = beh.cast_skill_once("e")
        self.assertIs(res2, SkillCastResult.CONFIRMED)
        self.assertGreater(beh.confirmed_remaining(("e",), 12.0), 0.0)

    # ---- 2. 零耗时记账步不虚增仿真时间 ----

    def test_morwyn_zero_step_advance_keeps_e_followup_without_fake_idle_delay(self) -> None:
        base = next(s for s in sim.build_scenarios() if s.name == "morwyn_mitty_starborn_quickswap")
        spec = sim.ScenarioSpec(**{**base.__dict__, "duration": 10.0, "zero_step_advance": 0.0})
        res = sim.SimWorld(spec).run()
        morwyn_e_times = [
            e["t"]
            for e in res["trace"]
            if e["char"] == "Morwyn" and e["kind"] == "skill_once" and e["detail"]["key"] == "e"
        ]
        self.assertGreaterEqual(len(morwyn_e_times), 2)
        # 确认每组 Morwyn E 后都有连续 3A 跟进（不因 E 进入冷却而被跳过）
        trace = res["trace"]
        e_indices = [
            i
            for i, e in enumerate(trace)
            if e["char"] == "Morwyn" and e["kind"] == "skill_once" and e["detail"]["key"] == "e"
        ]
        for idx in e_indices[:2]:
            followups = [e for e in trace[idx + 1 : idx + 4] if e["char"] == "Morwyn" and e["kind"] == "normal"]
            self.assertEqual(len(followups), 3, f"expected 3A after Morwyn E at {trace[idx]['t']}")

    # ---- 3. 破防插队 R 取消/切人后不残留标记 ----

    def test_break_r_flag_resets_after_queue_clear_or_switch(self) -> None:
        for team, ally_idx, flag_name in (
            (("MinamotoChiyo", "Cathbelle", "Luruka"), 2, "_luruka_break_r_active"),
            (("Peipei", "Luruka", "Abby"), 2, "_abby_break_r_active"),
        ):
            with self.subTest(team=team):
                w = self._make_world("break_r_cancel", team, duration=10.0)
                axis = w.scheduler.axes.axes[0]
                ally = w.combat.chars[ally_idx]
                ally_b = w.scheduler.behavior_for(ally)
                w.combat.switch_to(ally)
                w.combat.state.boss = BossState(present=True, broken=True)
                with patch.object(ally_b, "skill_ready", return_value=True):
                    w.combat.emit("boss.broken")
                    w.scheduler.process_events()
                self.assertTrue(getattr(axis, flag_name))

                # 模拟黄光/外部清队列，取消插队 R 并等切人 CD 结束
                w.scheduler.clear_actions()
                w.advance(w.spec.switch_cd + 0.1)
                with patch.object(ally_b, "skill_ready", return_value=False):
                    w.combat.emit("boss.broken")
                    w.scheduler.process_events()
                    self.assertTrue(w.scheduler.apply_pending_switch(ally))
                self.assertEqual(w.combat.state.current_index, 0)
                self.assertFalse(getattr(axis, flag_name))

    # ---- 4. 辅助计划取消不提前记冷却 + 空回合收尾不刷增益 ----

    def test_support_plan_cancel_does_not_mark_cooldown_or_refresh_buff(self) -> None:
        w = self._make_world("sup_cancel", ("Ruby", "Abby", "LanXiangzi"), duration=12.0)
        axis = w.scheduler.axes.axes[0]
        sup = w.combat.chars[2]
        sup_b = w.scheduler.behavior_for(sup)
        w.combat.switch_to(sup)
        steps = axis.plan_for(sup)
        assert steps
        # 仅构建计划尚未执行：所有就绪技能不应提前进入冷却
        for key in ("q", "e", "r"):
            self.assertFalse(w.combat.state.timers.is_active(("char", 2, f"ruby_support_{key}_cd")))
        # 模拟空回合直接收尾：发交接事件，不授予 amplify_buff
        sup_b.execute_step(steps[-1])
        w.scheduler.process_events()
        self.assertFalse(w.combat.state.timers.is_active(("team", "amplify_buff")))
        self.assertIsNotNone(w.scheduler.handoffs.pending)

    # ---- 5. Abby / Cathbelle 第二组刷新 E 跳过不打幽灵重击 ----

    def test_abby_and_cathbelle_skip_stale_refresh_heavy(self) -> None:
        for char_name in ("Abby", "Cathbelle"):
            with self.subTest(char_name=char_name):
                w = self._make_world(
                    f"{char_name.lower()}_stale_e", ("MinamotoChiyo", char_name, "Luruka"), duration=12.0
                )
                ch = w.combat.chars[1]
                w.combat.switch_to(ch)
                beh = w.scheduler.behavior_for(ch)
                prefix = "abby_refresh_e_gather" if char_name == "Abby" else "cathbelle_refresh_e_heavy"
                steps = beh.plan_actions()
                assert steps
                idx = next(i for i, st in enumerate(steps) if st.name == f"{prefix}_reset")
                beh._e_casted_for_heavy = True
                holds_before = w.action_counts[char_name]["hold"]
                with patch.object(beh, "skill_ready", return_value=False):
                    for st in steps[idx : idx + 3]:
                        beh.execute_step(st)
                self.assertFalse(beh._e_casted_for_heavy)
                self.assertEqual(w.action_counts[char_name]["hold"], holds_before)

    # ---- 6. Luruka / Maple R 未就绪写入退避抑制空切 ----

    def test_luruka_and_maple_r_unavailable_suppresses_useful_turn(self) -> None:
        w = self._make_world(
            "r_backoff",
            ("TushanXiaoyu", "Maple", "Luruka"),
            duration=20.0,
            r_disabled_chars=("Maple", "Luruka"),
        )
        maple = w.combat.chars[1]
        luruka = w.combat.chars[2]
        maple_b = w.scheduler.behavior_for(maple)
        luruka_b = w.scheduler.behavior_for(luruka)

        w.combat.switch_to(maple)
        for st in maple_b.setup_steps():
            if st.name == "maple_r":
                maple_b.execute_step(st)
        self.assertTrue(w.combat.state.timers.is_active(("char", 1, "maple_r_used")))

        w.combat.switch_to(luruka)
        for st in luruka_b.plan_actions() or ():
            if st.name == "luruka_r":
                luruka_b.execute_step(st)
        self.assertTrue(w.combat.state.timers.is_active(("char", 2, "luruka_r_used")))

    # ---- 7. 涂山小玉 + 枫 + 星临者追踪 starborn 冷却与离场增益 ----

    def test_tushan_starborn_updates_cd_r_and_outro_timers(self) -> None:
        w = self._make_world(
            "tushan_starborn_timers",
            ("TushanXiaoyu", "Maple", "Starborn"),
            duration=30.0,
        )
        axis = w.scheduler.axes.axes[0]
        sb = w.combat.chars[2]
        sb_b = w.scheduler.behavior_for(sb)
        w.combat.switch_to(sb)
        steps = axis.plan_for(sb)
        assert steps
        for st in steps:
            sb_b.execute_step(st)
        self.assertTrue(w.combat.state.timers.is_active(("char", 2, "starborn_e_cd")))
        self.assertTrue(w.combat.state.timers.is_active(("char", 2, "starborn_r_used")))
        self.assertTrue(w.combat.state.timers.is_active(("team", "starborn_outro")))
        self.assertFalse(sb_b.has_useful_turn())

    # ---- 8. 源千代 _broken_stays 不在条件检查时清零 ----

    def test_chiyo_broken_stays_only_resets_on_completed_handoff(self) -> None:
        w = self._make_world("chiyo_broken_stays", ("MinamotoChiyo", "Cathbelle", "Luruka"), duration=15.0)
        axis = w.scheduler.axes.axes[0]
        core = axis._chiyo
        axis._phase = "chiyo_burst"
        core._broken_stays = 1
        w.combat.state.boss = BossState(present=True, broken=True)
        # 阻塞所有队友切入，确保条件评估和复核阶段不提前重置 _broken_stays。
        w._forced_blocked_slots[1] = 5.0
        w._forced_blocked_slots[2] = 5.0
        w.combat.emit(core.ROTATION_DONE, source=core.char)
        w.scheduler.process_events()
        self.assertFalse(w.scheduler.apply_pending_switch(core.char))
        self.assertEqual(core._broken_stays, 1)
        # 解除阻塞并完成离场交接后才清零。
        w._forced_blocked_slots.clear()
        w.combat.emit(core.ROTATION_DONE, source=core.char)
        w.scheduler.process_events()
        self.assertTrue(w.scheduler.apply_pending_switch(core.char))
        self.assertEqual(core._broken_stays, 0)

    def test_external_switch_before_flash_keeps_new_parry_queue(self) -> None:
        w = self._make_world(
            "external_parry",
            ("Peipei", "Pengpeng", "Cathbelle"),
            timeline=(
                sim.ScriptedEvent(0.1, "external_switch", {"slot": 2}),
                sim.ScriptedEvent(0.1, "flash_yellow", {"preempt": False}),
            ),
        )
        scheduler = w.scheduler
        scheduler._sync_turn_owner(w.combat.chars[0])
        w.advance(0.1)
        self.assertEqual(w.combat.state.current_index, 2)
        self.assertEqual(w.switch_count, 0)
        with patch.object(w.task.executor, "nullable_frame", return_value=None):
            scheduler._on_frame()
        queued = scheduler.next_action_name()
        self.assertTrue(queued)
        scheduler._prepare_turn()
        self.assertEqual(scheduler.next_action_name(), queued)

    def test_forced_switch_cooldown_is_visible_to_workshop_ranking(self) -> None:
        w = self._make_world(
            "cooldown",
            ("Shalle", "Abby", "Luruka"),
            timeline=(sim.ScriptedEvent(0.0, "block_switch", {"slot": 1, "duration": 1.5}),),
        )
        w.advance(0.5)
        self.assertAlmostEqual(w.combat.switch_cooldown_remaining(w.combat.chars[1]), 1.0)
        w.advance(1.1)
        self.assertFalse(w.combat.on_switch_cooldown(w.combat.chars[1]))

    def test_timeout_switch_ends_chiyo_extension(self) -> None:
        w = self._make_world("chiyo_expire", ("MinamotoChiyo", "Cathbelle", "Luruka"))
        core = w.scheduler.behavior_for(w.combat.chars[0])
        w.scheduler._sync_turn_owner(core.char)
        core._broken_stays = 1
        w.advance(core.MAX_FIELD_DURATION + 1)
        self.assertTrue(w.scheduler._expire_turn(core.char, core))
        self.assertNotEqual(w.combat.state.current_index, 0)
        self.assertEqual(core._broken_stays, 0)

    def test_unconfirmed_luruka_e_does_not_grant_endow(self) -> None:
        w = self._make_world("endow_sent", ("Luruka", "Abby", "Peipei"), partial_charge_returns_sent=True)
        luruka = w.scheduler.behavior_for(w.combat.chars[0])
        steps = luruka.plan_actions()
        for step in steps:
            if step.op == "cast_wisdom_spirits" or step.name == "mark_endow_buff":
                luruka.execute_step(step)
        self.assertFalse(w.combat.state.timers.is_active(("team", "endow_buff")))
        self.assertFalse(w.scheduler.tags.has("Buff.Team.endow_buff"))

    def test_boss_broken_during_switch_triggers_handoff_after_switch_confirms(self) -> None:
        w = self._make_world("break_during_switch", ("Luruka", "Starborn", "TushanXiaoyu"), duration=10.0)
        luruka, starborn, xiaoyu = w.combat.chars
        orig_switch = w.combat.switch_to

        def switch_with_break(target, post_action=None, abort_on_unexpected_switch=False):
            w.combat.emit("role.endow_ready", source=luruka)
            w.combat.state.boss = BossState(present=True, broken=True)
            w.combat.emit("boss.broken")
            w.scheduler.process_events()
            return orig_switch(target, post_action=post_action, abort_on_unexpected_switch=abort_on_unexpected_switch)

        with patch.object(w.combat, "switch_to", side_effect=switch_with_break):
            w.scheduler.handoffs.execute_switch(starborn, on_switched=w.scheduler._on_switched)

        self.assertIs(w.combat.get_current_char(), starborn)
        w.scheduler.process_events()
        self.assertTrue(w.scheduler.apply_pending_switch(starborn))
        self.assertIs(w.combat.get_current_char(), xiaoyu)

    def test_completed_turn_handoff_updates_last_perform_end_for_support(self) -> None:
        w = self._make_world("support_perform_end", ("Luruka", "Abby", "MinamotoChiyo"), duration=15.0)
        luruka = w.combat.chars[0]
        self.assertEqual(luruka.last_perform_end, -1.0)
        for _ in range(20):
            w.scheduler.step()
            if w.combat.get_current_char() is not luruka:
                break
        self.assertIsNot(w.combat.get_current_char(), luruka)
        self.assertGreaterEqual(luruka.last_perform_end, 0.0)
