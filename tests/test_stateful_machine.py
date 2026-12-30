"""无依赖有状态随机序列测试（类似 Hypothesis RuleBasedStateMachine）。

对任意事件组合（切人、破防/恢复、黄光抢占、清队列、推进时钟、技能返回
CONFIRMED / SENT / NOT_SENT、规划与单步执行）持续检验状态机不变量，
失败时自动打印可复现的 seed 与完整操作序列。
"""

from __future__ import annotations

import random
import unittest

import ok_ap_combat_simulator as sim
from ok_ap_combat_simulator import invariants
from tests.host import BossState, SkillCastResult


class StatefulSchedulerFuzzTest(unittest.TestCase):
    def _run_sequence(self, team: tuple[str, ...], seed: int, steps: int = 80) -> None:
        rng = random.Random(seed)
        spec = sim.ScenarioSpec(
            name=f"fuzz_{seed}",
            description="",
            team=team,
            duration=120.0,
            max_steps=500,
            partial_charge_returns_sent=True,
            zero_step_advance=0.05,
        )
        world = sim.SimWorld(spec)
        world.scheduler._opening = False
        forced_result: SkillCastResult | None = None
        orig_cast = world.do_cast_skill

        def _cast(char, key: str, *, once: bool, settle: float = 0.35) -> SkillCastResult:
            if forced_result is SkillCastResult.SENT:
                return SkillCastResult.SENT
            if forced_result is SkillCastResult.NOT_SENT:
                return SkillCastResult.NOT_SENT
            return orig_cast(char, key, once=once, settle=settle)

        world.do_cast_skill = _cast  # type: ignore[method-assign]
        ops_log: list[str] = []
        actions = (
            "switch",
            "switch_with_break",
            "break",
            "recover",
            "flash_yellow",
            "clear_queue",
            "advance",
            "step_ok",
            "step_sent",
            "step_drop",
        )

        for step_idx in range(steps):
            op = rng.choice(actions)
            ops_log.append(f"{step_idx}:{op}")
            try:
                if op == "switch":
                    target = rng.choice(world.combat.chars)
                    if target is not world.combat.get_current_char():
                        world.combat.switch_to(target)
                        if hasattr(world.scheduler, "advance_epoch"):
                            world.scheduler.advance_epoch("fuzz_switch")
                elif op == "switch_with_break":
                    target = rng.choice(world.combat.chars)
                    cur = world.combat.get_current_char()
                    if target is not cur and cur is not None:
                        orig_switch = world.combat.switch_to

                        def _switch_mid_break(
                            t, *, post_action=None, abort_on_unexpected_switch=False, _prev=cur, _orig=orig_switch
                        ):
                            world.combat.emit("fuzz.stale_mid_switch", source=_prev)
                            world.combat.state.boss = BossState(present=True, broken=True)
                            world.combat.emit("boss.broken")
                            return _orig(
                                t, post_action=post_action, abort_on_unexpected_switch=abort_on_unexpected_switch
                            )

                        world.combat.switch_to = _switch_mid_break  # type: ignore[method-assign]
                        try:
                            world.scheduler.handoffs.execute_switch(target, on_switched=world.scheduler._on_switched)
                        finally:
                            world.combat.switch_to = orig_switch  # type: ignore[method-assign]
                        world.scheduler.process_events()
                elif op == "break":
                    world.combat.state.boss = BossState(present=True, broken=True)
                    world.combat.emit("boss.broken")
                    world.scheduler.process_events()
                elif op == "recover":
                    world.combat.state.boss = BossState(present=True, broken=False)
                    world.scheduler.process_events()
                elif op == "flash_yellow":
                    world.combat.emit("combat.flash_yellow", source=world._cur_char(), color="yellow")
                    world.scheduler.process_events()
                elif op == "clear_queue":
                    world.scheduler.clear_actions()
                elif op == "advance":
                    world.advance(rng.uniform(0.05, 1.8))
                else:
                    forced_result = {
                        "step_ok": None,
                        "step_sent": SkillCastResult.SENT,
                        "step_drop": SkillCastResult.NOT_SENT,
                    }[op]
                    world.scheduler.step(frame=object())
                    forced_result = None
            except Exception as exc:
                self.fail(
                    f"seed={seed} team={team} crash at {ops_log[-1]}: {type(exc).__name__}: {exc}\nlog={ops_log[-15:]}"
                )
            finally:
                forced_result = None

            # 每个事件后核查：无残留 *_break_r_active 锁
            lock_vios = invariants.check_no_stale_break_r_locks(world.scheduler)
            self.assertEqual(lock_vios, [], f"seed={seed} team={team} log={ops_log[-15:]} vio={lock_vios}")

            # 对所有队伍轴统一检查交接规则与角色判定的无副作用性，不再只检查单个队伍轴
            check_events = ["role.dps_done"]
            if world.scheduler.axes.axes:
                core = getattr(world.scheduler.axes.axes[0], "_core", None)
                done_ev = getattr(core, "ROTATION_DONE", "") or getattr(core, "DONE_EVENT", "")
                if done_ev and done_ev not in check_events:
                    check_events.append(done_ev)
            pure_vios = [
                v
                for v in invariants.check_pure_conditions(world.scheduler, events=tuple(check_events))
                if not v.context.get("label", "").startswith("step:shalle_")
            ]
            self.assertEqual(pure_vios, [], f"seed={seed} team={team} log={ops_log[-15:]} vio={pure_vios}")

    def test_stateful_fuzz_across_six_teams(self) -> None:
        teams = (
            ("MinamotoChiyo", "Cathbelle", "Luruka"),
            ("Peipei", "Luruka", "Abby"),
            ("Morwyn", "Mitty", "Starborn"),
            ("Ruby", "Faridah", "Luruka"),
            ("Shalle", "Abby", "Luruka"),
            ("TushanXiaoyu", "Maple", "Starborn"),
        )
        for team in teams:
            for seed in (1, 7, 42):
                with self.subTest(team=team, seed=seed):
                    self._run_sequence(team, seed)
