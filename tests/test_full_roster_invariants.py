"""全角色与全队伍轴通用仿真不变量测试。

自动从 CharFactory() 发现所有内置角色，不硬编码角色名单，
将已知缺陷类别推广到全角色与全队伍轴，防止“修一个测一个”。
"""

from __future__ import annotations

import unittest
from unittest.mock import patch

import ok_ap_combat_simulator as sim
from ok_ap_combat_simulator import invariants
from ok_ap_combat_simulator.game_data import switch_frame, timings
from tests.host import (
    TAG_BOSS_BROKEN,
    VISION_KEYS,
    AxisRule,
    BossState,
    CharFactory,
    CombatPolicy,
    DefaultScheduler,
    InterruptKind,
    PerformResult,
    RoleAssaultBehavior,
    RoleDPSBehavior,
    act_custom,
)


def _all_builtin_char_names() -> tuple[str, ...]:
    return tuple(spec.canonical_name for spec in CharFactory().characters)


_REPRESENTATIVE_TEAMS: tuple[tuple[str, ...], ...] = (
    ("MinamotoChiyo", "Cathbelle", "LanXiangzi"),
    ("MinamotoChiyo", "Cathbelle", "Luruka"),
    ("MinamotoChiyo", "Abby", "Luruka"),
    ("Morwyn", "Mitty", "Starborn"),
    ("Peipei", "Cathbelle", "Anais"),
    ("Peipei", "Abby", "Luruka"),
    ("Ruby", "Faridah", "Luruka"),
    ("Ruby", "Mitty", "Luruka"),
    ("Shalle", "Abby", "Luruka"),
    ("TushanXiaoyu", "Starborn", "Mitty"),
    ("TushanXiaoyu", "Maple", "Metsa"),
)


class FullRosterInvariantSimTest(unittest.TestCase):
    def _make_world(self, name: str, team: tuple[str, ...], **kwargs) -> sim.SimWorld:
        spec = sim.ScenarioSpec(name=name, description="", team=team, **kwargs)
        world = sim.SimWorld(spec)
        world.scheduler._opening = False
        return world

    def test_all_builtin_chars_plan_and_execute_cleanly_in_scheduler_and_rotation(self) -> None:
        """全角色：微动作队列执行与工坊整段 perform_rotation 均无异常、无未知 char_op、无不变量违规。"""
        for char_name in _all_builtin_char_names():
            with self.subTest(char=char_name):
                # 1. 微动作调度器路径（技能就绪 + 冷却中两轮）
                w = self._make_world(f"roster_sched_{char_name}", (char_name, "BaseChar", "BaseChar"), duration=12.0)
                char = w.combat.chars[0]
                beh = w.scheduler.behavior_for(char)
                steps = beh.plan_actions()
                self.assertIsNotNone(steps)
                for _ in range(30):
                    w.scheduler.step(frame=object())
                    if w.combat.get_current_char() is not char or w.now >= 10.0:
                        break
                self.assertEqual(invariants.check_no_stale_break_r_locks(w.scheduler), [])
                self.assertEqual(invariants.check_pure_conditions(w.scheduler), [])

                # 2. 工坊整段 perform_rotation 路径
                w2 = self._make_world(f"roster_rot_{char_name}", (char_name, "BaseChar", "BaseChar"), duration=12.0)
                beh2 = w2.scheduler.behavior_for(w2.combat.chars[0])
                beh2.perform_rotation()

    def test_all_builtin_chars_completed_handoff_updates_perform_end_and_mid_preempt_does_not(self) -> None:
        """全角色：完整回合经事件立即交接必须更新 last_perform_end；中途破防抢占不得记作完整回合。"""
        for char_name in _all_builtin_char_names():
            with self.subTest(char=char_name):
                w = self._make_world(f"roster_end_{char_name}", (char_name, "TushanXiaoyu", "BaseChar"), duration=15.0)
                actor, dps, _ = w.combat.chars
                w.scheduler._rules_loaded = True
                w.scheduler._axis_rules = [
                    AxisRule(
                        name="roster.done_to_dps",
                        event="roster.done",
                        source_index=actor.index,
                        target=dps,
                        priority=40,
                    ),
                    AxisRule(
                        name="roster.broken_to_dps",
                        event="boss.broken",
                        target=dps,
                        priority=45,
                    ),
                ]
                # 完整回合立即交接 -> last_perform_end >= 0
                w.scheduler._sync_turn_owner(actor)
                w.scheduler._start_plan(
                    actor,
                    (act_custom(lambda c, b: (b.emit("roster.done"), PerformResult.COMPLETE)[1], name="finish"),),
                )
                w.scheduler.step(frame=object())
                self.assertIs(w.combat.get_current_char(), dps)
                self.assertGreaterEqual(actor.last_perform_end, 0.0)

                # 中途破防抢占（队列仍有后续步骤）-> last_perform_end 不得更新
                w.advance(2.0)
                w.combat.switch_to(actor)
                w.advance(2.0)
                w.scheduler._sync_turn_owner(actor)
                w.combat.slot_state(actor).last_perform_end = -1.0
                w.scheduler._start_plan(
                    actor,
                    (
                        act_custom(lambda c, b: (c.emit("boss.broken"), PerformResult.COMPLETE)[1], name="mid"),
                        act_custom(lambda c, b: PerformResult.COMPLETE, name="tail"),
                    ),
                )
                w.scheduler.step(frame=object())
                self.assertIs(w.combat.get_current_char(), dps)
                self.assertEqual(actor.last_perform_end, -1.0)

    def test_all_builtin_chars_with_custom_skill_ops_use_them_in_default_plan(self) -> None:
        """全角色：若角色专属 Behavior 覆写了 has_useful_turn 并定义了技能 op_*，默认 plan_actions 必须实际引用。"""
        for char_name in _all_builtin_char_names():
            with self.subTest(char=char_name):
                w = self._make_world(f"roster_ops_{char_name}", (char_name, "BaseChar", "BaseChar"), duration=8.0)
                beh = w.scheduler.behavior_for(w.combat.chars[0])
                cls = type(beh)
                # 检查类自身直接定义（非继承）的 op_<name>_e / op_<name>_r 方法
                own_skill_ops = [
                    name[3:]
                    for name, val in vars(cls).items()
                    if callable(val) and name.startswith("op_") and name.endswith(("_e", "_r"))
                ]
                if not own_skill_ops or "has_useful_turn" not in vars(cls):
                    continue
                steps = beh.plan_actions() or ()
                used_ops = {step.op for step in steps if step.kind == "char_op"}
                for op_name in own_skill_ops:
                    self.assertIn(
                        op_name,
                        used_ops,
                        f"{cls.__name__} defines op_{op_name} and has_useful_turn(), "
                        f"but default plan_actions() only calls {sorted(used_ops)}",
                    )

    def test_all_builtin_chars_handle_attack_failure_without_crash(self) -> None:
        """全角色：普攻/重击返回 False 时，微动作队列步骤必须安全返回 RETRY 或退出，不得崩溃或死循环。"""
        for char_name in _all_builtin_char_names():
            with self.subTest(char=char_name):
                w = self._make_world(f"roster_atkfail_{char_name}", (char_name, "BaseChar", "BaseChar"), duration=8.0)
                char = w.combat.chars[0]
                with (
                    patch.object(w, "do_normal", return_value=False),
                    patch.object(w, "do_hold", return_value=False),
                ):
                    for _ in range(15):
                        w.scheduler.step(frame=object())
                        if w.combat.get_current_char() is not char or w.now >= 6.0:
                            break

    def test_all_team_axes_preserve_boss_broken_arriving_during_switch(self) -> None:
        """全队伍轴：切人进行期间首次识别到 boss.broken 且同时产生旧角色事件，切人确认后必须触发破防交接。"""
        teams = (
            ("MinamotoChiyo", "Cathbelle", "Luruka"),
            ("Peipei", "Luruka", "Abby"),
            ("Morwyn", "Mitty", "Starborn"),
            ("Ruby", "Faridah", "Luruka"),
            ("Shalle", "Abby", "Luruka"),
            ("TushanXiaoyu", "Maple", "Starborn"),
            ("Luruka", "Starborn", "TushanXiaoyu"),
        )
        for team in teams:
            with self.subTest(team=team):
                w = self._make_world(f"mid_switch_break_{team[0]}", team, duration=15.0)
                # 找到一个非 DPS 起点、一个非 DPS 切入目标，以及队内主 C/输出位
                dps_chars = [c for c in w.combat.chars if isinstance(w.scheduler.behavior_for(c), RoleDPSBehavior)]
                non_dps = [c for c in w.combat.chars if c not in dps_chars]
                if not dps_chars or len(non_dps) < 2:
                    continue
                start_char, mid_target = non_dps[0], non_dps[1]
                w.combat.switch_to(start_char)
                w.advance(2.0)
                w.scheduler._sync_turn_owner(start_char)
                orig_switch = w.combat.switch_to

                def _switch_with_break(
                    target,
                    *,
                    post_action=None,
                    abort_on_unexpected_switch=False,
                    _w=w,
                    _orig=orig_switch,
                    _prev=start_char,
                ):
                    _w.combat.emit("stale.old_char_event", source=_prev)
                    _w.combat.state.boss = BossState(present=True, broken=True)
                    _w.combat.emit("boss.broken")
                    return _orig(target, post_action=post_action, abort_on_unexpected_switch=abort_on_unexpected_switch)

                with patch.object(w.combat, "switch_to", side_effect=_switch_with_break):
                    w.scheduler.handoffs.execute_switch(mid_target, on_switched=w.scheduler._on_switched)

                self.assertIs(w.combat.get_current_char(), mid_target)
                w.scheduler.process_events()
                self.assertTrue(
                    w.scheduler.tags.has(TAG_BOSS_BROKEN),
                    f"TAG_BOSS_BROKEN missing after switch on {team}",
                )
                # 切人确认后 boss.broken 不得丢失：要么触发切往输出位，要么触发队内破防插队 R
                if not w.scheduler.behavior_for(mid_target).break_grace_ready():
                    if "break_r" in w.scheduler.next_action_name():
                        continue
                    switched = w.scheduler.apply_pending_switch(mid_target)
                    self.assertTrue(switched, f"boss.broken during switch was lost on {team}")
                    self.assertIn(w.combat.get_current_char(), dps_chars)

    def test_default_scheduler_subclass_mode_is_independent_of_plan_key(self) -> None:
        """任意 DefaultScheduler 派生类在不显式声明 use_character_actions 时，行为不因 plan_key 分叉。"""

        class PolicyOnlyPlan(DefaultScheduler):
            policy = CombatPolicy(auto_break_shield=False)

        class ExplicitMicroPlan(DefaultScheduler):
            use_character_actions = False
            policy = CombatPolicy(auto_break_shield=False)

        w = self._make_world("mode_check", ("Luruka", "Abby", "Peipei"), duration=5.0)
        for cls, expected in ((PolicyOnlyPlan, True), (ExplicitMicroPlan, False)):
            w.combat.plan_key = ""
            s_explicit = cls(w.combat)
            w.combat.plan_key = "workshop_plan"
            s_listed = cls(w.combat)
            self.assertEqual(s_explicit._character_actions, expected)
            self.assertEqual(s_listed._character_actions, expected)

    def test_all_builtin_chars_terminate_when_track_timers_disabled(self) -> None:
        """全角色：自定义策略关闭 track_timers（logic clock 停滞）时，所有角色仍能正常结束回合不死循环。"""
        for char_name in _all_builtin_char_names():
            with self.subTest(char=char_name):
                w = self._make_world(f"roster_notimer_{char_name}", (char_name, "BaseChar", "BaseChar"), duration=25.0)
                w.combat.state.set_policy(CombatPolicy(track_timers=False))
                # 冻结逻辑时钟（模拟真实 Combat.update_state 在 track_timers=False 时不推进 clock）
                w.combat.state.clock.now = 0.0
                orig_advance = w.advance

                def _advance_without_clock(dt: float, _orig=orig_advance, _w=w) -> None:
                    _orig(dt)
                    _w.combat.state.clock.now = 0.0

                with patch.object(w, "advance", side_effect=_advance_without_clock):
                    char = w.combat.chars[0]
                    finished = False
                    for _ in range(260):
                        w.scheduler.step(frame=object())
                        if w.combat.get_current_char() is not char or not w.scheduler.next_action_name():
                            finished = True
                            break
                    self.assertTrue(
                        finished,
                        f"{char_name} did not terminate within 260 steps when track_timers=False "
                        f"(stuck at {w.scheduler.next_action_name()!r})",
                    )

    def test_all_builtin_chars_unconfirmed_sent_does_not_set_cooldown_or_buff(self) -> None:
        """全角色：cast_skill_once 返回未确认 SENT 时，不得误记单层 E 冷却、蓄电、加速窗口或完整 R 计时。"""
        from src.char.base_char import SkillCastResult

        for char_name in _all_builtin_char_names():
            with self.subTest(char=char_name):
                w = self._make_world(f"roster_sent_{char_name}", (char_name, "BaseChar", "BaseChar"), duration=12.0)
                char = w.combat.chars[0]
                beh = w.scheduler.behavior_for(char)
                prev_confirmed = beh._confirmed_skills.copy()
                with (
                    patch.object(beh, "cast_skill_once", return_value=SkillCastResult.SENT),
                    patch.object(char, "cast_skill_once", return_value=SkillCastResult.SENT),
                    patch.object(beh, "cast_skill", return_value=False),
                    patch.object(char, "cast_skill", return_value=False),
                ):
                    for step in beh.plan_actions() or ():
                        if step.kind in ("skill_once", "char_op"):
                            beh.execute_step(step)
                self.assertEqual(
                    beh._confirmed_skills,
                    prev_confirmed,
                    f"{char_name} recorded confirmed skill on unconfirmed SENT",
                )
                if hasattr(beh, "_has_e_accel"):
                    self.assertFalse(beh._has_e_accel(), f"{char_name} activated E accel on unconfirmed SENT")
                timers = w.combat.state.timers
                for key in (
                    ("char", char.index, "starborn_e_cd"),
                    ("char", char.index, "mitty_e_cd"),
                    ("char", char.index, "mitty_charged"),
                    ("team", "luruka_wisdom_buff"),
                ):
                    self.assertFalse(timers.is_active(key), f"{char_name} set timer {key} on unconfirmed SENT")
                for key in (
                    ("char", char.index, "starborn_r_used"),
                    ("char", char.index, "mitty_r_buff"),
                    ("char", char.index, "luruka_r_used"),
                ):
                    if timers.is_active(key):
                        self.assertLessEqual(
                            timers.remaining(key),
                            10.0,
                            f"{char_name} set full-duration R timer {key} on unconfirmed SENT",
                        )

    def test_all_builtin_chars_empty_turn_does_not_refresh_team_buff(self) -> None:
        """全角色：技能全部未就绪/跳过的空回合不得刷新任何团队增益计时器。"""
        for char_name in _all_builtin_char_names():
            with self.subTest(char=char_name):
                w = self._make_world(f"roster_empty_{char_name}", (char_name, "BaseChar", "BaseChar"), duration=12.0)
                char = w.combat.chars[0]
                beh = w.scheduler.behavior_for(char)
                with (
                    patch.object(beh, "skill_ready", return_value=False),
                    patch.object(char, "skill_ready", return_value=False),
                ):
                    for step in beh.plan_actions() or ():
                        if step.kind in ("skill", "skill_once", "char_op", "custom"):
                            beh.execute_step(step)
                timers = w.combat.state.timers
                for buff_key in (
                    ("team", "endow_buff"),
                    ("team", "amplify_buff"),
                    ("team", "luruka_wisdom_buff"),
                ):
                    self.assertFalse(
                        timers.is_active(buff_key),
                        f"{char_name} refreshed {buff_key} on an empty turn with no skills cast",
                    )

    def test_all_builtin_chars_retry_window_uses_same_clock_base(self) -> None:
        """全角色：active_time 与逻辑时钟起点偏移时，原地重试窗口必须按 turn_elapsed() 正确过期。"""
        from src.combat.default_scheduler.actions import AbilityExecution, AbilityOutcome, act_skill_once

        for char_name in _all_builtin_char_names():
            with self.subTest(char=char_name):
                w = self._make_world(
                    f"roster_retry_clk_{char_name}", (char_name, "BaseChar", "BaseChar"), duration=30.0
                )
                char = w.combat.chars[0]
                beh = w.scheduler.behavior_for(char)
                w.now = 1000.0
                w.scheduler._turn_owner_index = char.index
                w.scheduler._turn_start_time = 1000.0
                w.scheduler._turn_acted = False
                w.now = 1010.0
                w.combat.state.clock.now = 10.0
                step = act_skill_once("e", name="retry_e")
                ex = AbilityExecution(outcome=AbilityOutcome.FAILED, result=PerformResult.RETRY)
                with patch.object(beh, "skill_ready", return_value=True):
                    self.assertFalse(
                        w.scheduler._should_retry_step_in_place(char, beh, step, ex),
                        f"{char_name} allowed in-place retry past window due to clock mismatch",
                    )

    def test_all_builtin_chars_retry_check_revalidates_queue_revision(self) -> None:
        """全角色：重试判定期间（skill_ready 取帧回调）若队列被替换，不得篡改新计划。"""
        from src.combat.default_scheduler.actions import act_skill_once

        for char_name in _all_builtin_char_names():
            for ready_result in (True, False):
                with self.subTest(char=char_name, ready=ready_result):
                    w = self._make_world(
                        f"roster_retry_rev_{char_name}_{ready_result}",
                        (char_name, "BaseChar", "BaseChar"),
                        duration=15.0,
                    )
                    char = w.combat.chars[0]
                    beh = w.scheduler.behavior_for(char)
                    w.scheduler._sync_turn_owner(char)
                    old_step = act_skill_once("e", on_fail="retry", name="old_failed_e")
                    new_step = act_custom(lambda c, b: PerformResult.COMPLETE, name="replaced_plan_step")
                    w.scheduler._start_plan(char, (old_step,))

                    def _replace_queue_during_check(key: str, *, frame=None) -> bool:
                        w.scheduler.enqueue_actions((new_step,), mode="replace", owner_index=char.index)
                        return ready_result

                    with (
                        patch.object(
                            w.scheduler.runner,
                            "execute_step",
                            return_value=__import__(
                                "src.combat.default_scheduler.actions", fromlist=["AbilityExecution", "AbilityOutcome"]
                            ).AbilityExecution(
                                outcome=__import__(
                                    "src.combat.default_scheduler.actions", fromlist=["AbilityOutcome"]
                                ).AbilityOutcome.FAILED,
                                result=PerformResult.RETRY,
                            ),
                        ),
                        patch.object(beh, "skill_ready", side_effect=_replace_queue_during_check),
                    ):
                        w.scheduler._run_queued_step(char, beh, frame=object())
                    self.assertEqual(
                        w.scheduler.next_action_name(),
                        "replaced_plan_step",
                        f"{char_name} (ready={ready_result}) corrupted replaced queue after retry check",
                    )

    def test_all_team_axes_switch_out_resets_axis_state_only_on_success(self) -> None:
        """全队伍轴：任意路径成功离场必须触发 axis.on_switch_out 并重置驻场状态（如夏儿续场计数）。"""
        w = self._make_world("axis_switch_out", ("Shalle", "Abby", "Luruka"), duration=20.0)
        shalle, abby, _ = w.combat.chars
        w.scheduler._ensure_rules_loaded()
        axis = w.scheduler.axes.axes[0]
        w.scheduler._sync_turn_owner(shalle)
        axis._break_extends = 2
        # 未切换（同角色）不触发重置
        w.scheduler._sync_turn_owner(shalle)
        self.assertEqual(axis._break_extends, 2)
        # 任意路径确认切出到 Abby（包含超时轮换/手动切出）必须清零
        w.scheduler._record_observed_switch(abby)
        self.assertEqual(axis._break_extends, 0)

    def test_all_team_axes_off_field_skill_check_does_not_block_handoff(self) -> None:
        """全队伍轴：查询场外队友技能时不得因前台 skill_ready() 返回 False 而阻断交接退路。"""
        from src.combat.default_scheduler.axes.teams import TEAM_AXIS_CLASSES

        w = self._make_world("axis_off_field", ("Luruka", "Abby", "Shalle"), duration=20.0)
        luruka, abby, _ = w.combat.chars
        w.combat.state.current_index = luruka.index
        w.scheduler._ensure_rules_loaded()
        axis = w.scheduler.axes.axes[0]
        with patch.object(w.scheduler.behavior_for(abby), "skill_ready", return_value=False):
            self.assertTrue(
                axis._char_has_any_skill("Abby", ("q", "r", "e")),
                f"{axis.__class__.__name__} blocked off-field ally Abby using foreground skill_ready()",
            )
        # 验证 Boss 已破防且 Abby 被 can_execute_role_turn() 拒绝时，仍能立即回退交接给 Shalle
        w.combat.state.boss = BossState(present=True, broken=True)
        w.scheduler.process_events()
        with patch.object(w.scheduler.behavior_for(abby), "can_execute_role_turn", return_value=False):
            w.scheduler.behavior_for(luruka).emit("shalle.luruka_ult_done", _ttl=8.0)
            w.scheduler.process_events()
            switched = w.scheduler.apply_pending_switch(luruka)
            self.assertTrue(switched, "ShalleTeamAxis failed to fall back to Shalle when Abby was deferred")
            self.assertIs(w.combat.get_current_char(), w.combat.chars[2])
        # 确保所有注册的队伍轴类都提供 on_switch_out 钩子
        for axis_cls in TEAM_AXIS_CLASSES:
            self.assertTrue(hasattr(axis_cls, "on_switch_out"))

    def test_all_team_axes_have_unique_rule_names(self) -> None:
        """全队伍轴：在各自典型配队下，规则列表不得出现重复规则名。"""
        teams = (
            ("MinamotoChiyo", "Cathbelle", "Luruka"),
            ("Morwyn", "Mitty", "Starborn"),
            ("Peipei", "Abby", "Anais"),
            ("Ruby", "Luruka", "Faridah"),
            ("Shalle", "Abby", "Luruka"),
            ("TushanXiaoyu", "Mitty", "Luruka"),
        )
        for team in teams:
            with self.subTest(team=team):
                w = self._make_world(f"axis_uniq_{'_'.join(team)}", team, duration=15.0)
                w.scheduler._ensure_rules_loaded()
                for axis in w.scheduler.axes.axes:
                    names = [r.name for r in axis.get_axis_rules()]
                    dups = sorted({n for n in names if names.count(n) > 1})
                    self.assertEqual(dups, [], f"{axis.__class__.__name__} has duplicate rule names: {dups}")

    def test_all_builtin_chars_behavior_buff_duration_matches_char_class(self) -> None:
        """全角色：若角色类覆写了 BUFF_DURATION，其对应 Behavior 类必须保持一致。"""
        for spec in CharFactory().characters:
            cls = spec.cls
            beh_cls = cls.behavior_cls
            if beh_cls is None or "BUFF_DURATION" not in vars(cls):
                continue
            with self.subTest(char=spec.canonical_name):
                self.assertEqual(
                    beh_cls.BUFF_DURATION,
                    cls.BUFF_DURATION,
                    f"{beh_cls.__name__}.BUFF_DURATION ({beh_cls.BUFF_DURATION}) != "
                    f"{cls.__name__}.BUFF_DURATION ({cls.BUFF_DURATION})",
                )

    def test_event_appended_followup_does_not_mark_perform_end_early(self) -> None:
        """末步发出事件并由非切人规则追加后续动作时，不得在后续动作执行前提前登记 last_perform_end。"""
        w = self._make_world("followup_end", ("Luruka", "BaseChar", "BaseChar"), duration=10.0)
        actor = w.combat.chars[0]
        w.scheduler._rules_loaded = True
        w.scheduler._axis_rules = [
            AxisRule(
                name="test.append_followup",
                event="test.trigger_followup",
                source_index=actor.index,
                switch=False,
                step_mode="append",
                steps=(act_custom(lambda c, b: PerformResult.COMPLETE, name="followup_step"),),
                priority=40,
            ),
        ]
        w.scheduler._sync_turn_owner(actor)
        w.scheduler._start_plan(
            actor,
            (act_custom(lambda c, b: (b.emit("test.trigger_followup"), PerformResult.COMPLETE)[1], name="last"),),
        )
        w.scheduler.step(frame=object())
        # 事件追加了 followup_step，回合尚未结束，last_perform_end 必须仍为 -1
        self.assertEqual(w.scheduler.next_action_name(), "followup_step")
        self.assertEqual(actor.last_perform_end, -1.0)
        # 执行完追击步后，回合结束，last_perform_end 才更新
        w.scheduler.step(frame=object())
        self.assertGreaterEqual(actor.last_perform_end, 0.0)

    def test_snapshot_freshness_when_track_timers_disabled(self) -> None:
        """track_timers=False（逻辑时钟冻结）时，所有依赖视觉快照的角色均应与 update_snapshot 同源。"""
        from src.image.xiaoyu_fan import FanReading

        cases = (
            ("MinamotoChiyo", VISION_KEYS["MinamotoChiyo"], 4),
            ("Ruby", VISION_KEYS["Ruby"], 6),
            ("TushanXiaoyu", VISION_KEYS["TushanXiaoyu"], FanReading(angle=15.0, lit=True)),
        )
        for char_name, key, value in cases:
            with self.subTest(char=char_name):
                w = self._make_world(f"snap_notimer_{char_name}", (char_name, "BaseChar", "BaseChar"), duration=15.0)
                w.combat.state.set_policy(CombatPolicy(track_timers=False))
                w.combat.state.clock.now = 0.0
                w.advance(5.0)
                w.combat.state.clock.now = 0.0  # 保持逻辑时钟冻结
                snap = w.scheduler.update_snapshot(key, value)
                self.assertAlmostEqual(snap.timestamp, w.combat.task.active_time(), places=4)
                beh = w.scheduler.behavior_for(w.combat.chars[0])
                if char_name == "MinamotoChiyo":
                    self.assertEqual(beh._fire(), value)
                    w.now += 0.5  # 只推进 active_time()，不触发 _sync_vision_snapshots 覆盖旧快照
                    w.combat.state.clock.now = 0.0
                    self.assertIsNone(beh._fire())
                elif char_name == "Ruby":
                    self.assertEqual(beh._read_ammo_snapshot().value, value)
                else:
                    self.assertEqual(beh._read_fan_snapshot().value, value)

    def test_e_recharges_and_accel_advance_when_track_timers_disabled(self) -> None:
        """track_timers=False（逻辑时钟冻结）时，Luruka 与 Morwyn 的 E 充能与加速窗口仍应随 active_time() 推进。"""
        for char_name in ("Luruka", "Morwyn"):
            with self.subTest(char=char_name):
                w = self._make_world(f"echarge_notimer_{char_name}", (char_name, "BaseChar", "BaseChar"), duration=60.0)
                w.combat.state.set_policy(CombatPolicy(track_timers=False))
                w.combat.state.clock.now = 0.0
                w.advance(5.0)
                w.combat.state.clock.now = 0.0
                char = w.combat.chars[0]
                beh = w.scheduler.behavior_for(char)
                # 切到后台，避免 skill_ready("e") 覆盖估测充能
                w.combat.state.current_index = 1
                if char_name == "Luruka":
                    beh._mark_wisdom_spirit()
                    self.assertTrue(beh._has_e_accel())
                    w.advance(beh.E_ACCEL_WINDOW + 0.5)
                    w.combat.state.clock.now = 0.0
                    self.assertFalse(beh._has_e_accel())
                    w.advance(beh.E_CD)
                    w.combat.state.clock.now = 0.0
                    self.assertEqual(beh.estimated_e_charges(), beh.E_MAX_CHARGES)
                else:
                    beh._record_e_spent()
                    self.assertEqual(beh.estimated_e_charges(), beh.E_MAX_CHARGES - 1)
                    w.advance(beh.E_CD + 0.5)
                    w.combat.state.clock.now = 0.0
                    self.assertEqual(beh.estimated_e_charges(), beh.E_MAX_CHARGES)
                    # 两层全耗尽后 R 刷新 1 层，剩余 1 层应按 active_time() 计算到期时间
                    beh._record_e_spent()
                    beh._record_e_spent()
                    expected_base = w.combat.task.active_time()
                    beh._record_r_e_refresh()
                    self.assertAlmostEqual(beh._e_recharges[0], expected_base + beh.E_CD, places=4)

    def test_all_builtin_chars_frame_failure_or_switch_out_does_not_set_cooldown_backoff(self) -> None:
        """全角色：HUD 不可见（取帧失败）或角色已切出时，执行技能/收尾步不得误记 E/R 冷却退避。"""
        cd_suffixes = ("_e_cd", "_r_used", "_r_buff")
        for char_name in _all_builtin_char_names():
            for mode in ("hud_hidden", "switched_out"):
                with self.subTest(char=char_name, mode=mode):
                    w = self._make_world(f"no_cd_on_{mode}_{char_name}", (char_name, "BaseChar", "BaseChar"))
                    char = w.combat.chars[0]
                    beh = w.scheduler.behavior_for(char)
                    w.combat.state.timers.clear()
                    steps = list(beh.plan_actions() or ())
                    # 模拟 E/R 在当前帧不可见或已切出
                    if mode == "hud_hidden":
                        w.combat.state.hud_visible = False
                    else:
                        w.combat.state.current_index = 1
                    with patch.object(char, "skill_ready", return_value=False):
                        for step in steps:
                            if step.kind == "char_op":
                                beh.execute_char_op(step.op, step.params)
                            elif step.kind == "custom" and step.fn is not None:
                                step.fn(w.combat, beh)
                    active_timers = [
                        key
                        for key in list(w.combat.state.timers._entries)
                        if w.combat.state.timers.is_active(key)
                        and isinstance(key, tuple)
                        and any(isinstance(part, str) and part.endswith(cd_suffixes) for part in key)
                    ]
                    self.assertEqual(
                        active_timers,
                        [],
                        f"{char_name} 在 {mode} 下误记了冷却退避计时器: {active_timers}",
                    )

    def test_all_builtin_chars_attack_intervals_and_assault_cadence(self) -> None:
        """全角色：所有内置角色均声明有效逐段普攻间隔，且 RoleAssaultBehavior 实际按段驱动普攻冷却。"""
        assault_checked = 0
        for char_name in _all_builtin_char_names():
            with self.subTest(char=char_name):
                w = self._make_world(f"cadence_{char_name}", (char_name, "BaseChar", "BaseChar"))
                char = w.combat.chars[0]
                intervals = getattr(char, "ATTACK_STEP_INTERVALS", ())
                self.assertTrue(intervals, f"{char_name} 缺少 ATTACK_STEP_INTERVALS")
                for seg, expected in enumerate(intervals):
                    self.assertGreater(expected, 0.0)
                    self.assertAlmostEqual(char.attack_interval_for(seg), expected, places=4)
                beh = w.scheduler.behavior_for(char)
                if isinstance(beh, RoleAssaultBehavior) and type(beh) is RoleAssaultBehavior:
                    assault_checked += 1
                    w.combat.state.timers.clear()
                    beh.op_assault_init()
                    # 让 heavy_cd 保持激活，连续触发两次普攻 tick，验证按段写入 attack_cd
                    w.combat.state.timers.set(("action", beh.index, "heavy_cd"), 5.0)
                    attack_key = ("action", beh.index, "attack_cd")
                    observed: list[float] = []
                    for _ in range(min(3, len(intervals))):
                        beh._step_frame = object()
                        with patch.object(beh, "skill_ready", return_value=False):
                            beh.op_assault_tick()
                        observed.append(round(w.combat.state.timers.remaining(attack_key), 2))
                        w.combat.state.timers.cancel(attack_key)
                    self.assertEqual(observed, [round(v, 2) for v in intervals[: len(observed)]])
        self.assertGreater(assault_checked, 0)

    def test_all_team_axes_switch_cancel_steps_do_not_block_switch(self) -> None:
        """全队伍轴与全角色：所有 ActionStep 掩码有效，且标记为合轴重击的动作不得屏蔽 SWITCH。"""
        for team in _REPRESENTATIVE_TEAMS:
            with self.subTest(team=team):
                w = self._make_world(f"axis_mask_{'_'.join(team)}", team)
                for char in w.combat.chars:
                    beh = w.scheduler.behavior_for(char)
                    for step in beh.plan_actions() or ():
                        self.assertIsInstance(step.interrupt_block, InterruptKind)
                        if step.params.get("switch_cancel"):
                            self.assertNotIn(
                                InterruptKind.SWITCH,
                                step.interrupt_block,
                                f"{team}/{char.char_name}/{step.name} switch_cancel=True 不应屏蔽 SWITCH",
                            )

    def test_all_team_axes_break_handoff_conditions_are_non_reentrant_and_off_field_safe(self) -> None:
        """全队伍轴：破防事件与交接复核条件不得调用前台无帧 skill_ready()，且后台 skill_ready() 恒假时不阻断交接。"""
        for team in _REPRESENTATIVE_TEAMS:
            for on_field_idx in range(len(team)):
                with self.subTest(team=team, on_field=team[on_field_idx]):
                    w = self._make_world(f"reentrant_{'_'.join(team)}_{on_field_idx}", team, duration=15.0)
                    w.combat.state.current_index = on_field_idx
                    w.combat.task.frame = object()
                    w.scheduler._ensure_rules_loaded()
                    for ch in w.combat.chars:
                        w.combat.slot_state(ch).burst_ready = False

                    # 在场角色禁止无帧 skill_ready()（实机会经 action_frames 触发 _on_frame 重入递归），
                    # 后台角色模拟实机行为恒返回 False。
                    patches = []
                    for ch in w.combat.chars:
                        beh = w.scheduler.behavior_for(ch)

                        def _guard(key: str, *, frame=None, _ch=ch, _team=team) -> bool:
                            if _ch.is_current_char:
                                self.assertIsNotNone(
                                    frame,
                                    f"{_team} 中 {_ch.char_name} 在事件/交接条件内调用了无帧 skill_ready({key!r})",
                                )
                            return False

                        patches.append(patch.object(beh, "skill_ready", side_effect=_guard))
                    with patches[0], patches[1], patches[2]:
                        w.combat.set_boss(True)
                        w.combat.emit("boss.broken")
                        w.scheduler.process_events()
                        w.scheduler.apply_pending_switch(w.combat.chars[on_field_idx])

    def test_all_builtin_chars_hud_loss_during_break_preserves_break_cycle(self) -> None:
        """全角色：破防期间暂时丢失 HUD（BossState 默认值）不得误判为破防恢复并推进 _break_cycle。"""
        for char_name in _all_builtin_char_names():
            with self.subTest(char=char_name):
                w = self._make_world(f"hud_loss_{char_name}", (char_name, "BaseChar", "BaseChar"), duration=10.0)
                w.scheduler._ensure_rules_loaded()
                w.combat.state.boss = BossState(present=True, broken=True)
                w.scheduler._sync_state()
                cycle_before = w.scheduler._break_cycle
                # 模拟 hide_hud() / 暂时识别不到首领血条
                w.combat.state.boss = BossState(present=False, broken=False)
                w.scheduler._sync_state()
                self.assertEqual(
                    w.scheduler._break_cycle,
                    cycle_before,
                    f"{char_name} 在破防期间 HUD 暂时不可见时误推进了 _break_cycle",
                )
                # 恢复可见仍在破防，随后真正破防恢复才推进周期
                w.combat.state.boss = BossState(present=True, broken=True)
                w.scheduler._sync_state()
                self.assertEqual(w.scheduler._break_cycle, cycle_before)
                w.combat.state.boss = BossState(present=True, broken=False)
                w.scheduler._sync_state()
                self.assertEqual(w.scheduler._break_cycle, cycle_before + 1)

    def test_all_builtin_chars_opening_retry_budget_covers_entry_stiffness(self) -> None:
        """全角色：调度器首拍重试预算必须覆盖全角色解包入场星携技的最大后摇僵直，避免首拍空转。"""
        enter_dash = float(timings().get("enter_dash", 0.25))
        pre_input = float(timings().get("pre_input", 0.35))
        for char_name in _all_builtin_char_names():
            cancel_at = float(switch_frame(char_name, "entry").get("cancel_at", 0.0))
            if cancel_at <= enter_dash or cancel_at > 3.0:
                continue
            with self.subTest(char=char_name, cancel_at=cancel_at):
                stiffness = cancel_at - enter_dash
                needed_wait = max(0.0, stiffness - pre_input)
                self.assertGreaterEqual(
                    DefaultScheduler.OPENING_STEP_RETRY_WINDOW,
                    needed_wait,
                    f"{char_name} 入场僵直 {stiffness:.2f}s（预输入前需等 {needed_wait:.2f}s）超出 OPENING_STEP_RETRY_WINDOW",
                )
                needed_ticks = int(needed_wait / 0.08) + 1
                self.assertGreaterEqual(
                    DefaultScheduler.OPENING_STEP_RETRY_LIMIT,
                    needed_ticks,
                    f"{char_name} 入场僵直需 {needed_ticks} 次吞键重试，超出 OPENING_STEP_RETRY_LIMIT",
                )
