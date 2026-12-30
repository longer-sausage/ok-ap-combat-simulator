"""Reproducible input loss, confirmation delay and snapshot jitter simulations."""

from __future__ import annotations

import random
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any

from . import invariants
from .engine import SimWorld
from .scenarios import ScenarioSpec, ScriptedEvent
from .scheduler_loader import LoadedScheduler, load_scheduler

if TYPE_CHECKING:
    from src.char.base_char import BaseChar, SkillCastResult


@dataclass(frozen=True)
class FaultProfile:
    """单组随机故障注入配置。"""

    seed: int = 42
    swallow_prob: float = 0.08
    delayed_cd_prob: float = 0.15
    delayed_cd_extra_sec: float = 0.25
    jitter_vision_prob: float = 0.05
    attack_fail_prob: float = 0.0
    mid_switch_event_prob: float = 0.0
    partial_charge_returns_sent: bool = True
    zero_step_advance: float = 0.02
    switch_duration: float | None = None
    switch_stiffness: float = 0.0
    switch_stiffness_mode: str = "swallow"
    switch_global_lock: float = 0.0
    use_entry_cancel_frames: bool = False
    exit_buff_delay: bool = False
    switch_swallow_prob: float = 0.0

    def __post_init__(self) -> None:
        probabilities = (
            self.swallow_prob,
            self.delayed_cd_prob,
            self.jitter_vision_prob,
            self.attack_fail_prob,
            self.mid_switch_event_prob,
            self.switch_swallow_prob,
        )
        if any(not 0 <= value <= 1 for value in probabilities):
            raise ValueError("故障概率必须在 0 到 1 之间")


def knockout_variants(spec: ScenarioSpec) -> list[ScenarioSpec]:
    """每名队员分别倒地一次。保留原有破防、闪光等事件，恢复后继续调度。"""
    if len(spec.team) < 2:
        raise ValueError("倒地回放至少需要两名队员")
    down = spec.duration * 0.2
    return [
        replace(
            spec,
            name=f"{spec.name}__ko_{index}",
            timeline=(
                *spec.timeline,
                ScriptedEvent(down, "external_switch", {"slot": (index + 1) % len(spec.team)}),
                ScriptedEvent(down, "knockout", {"slot": index}),
                ScriptedEvent(spec.duration * 0.6, "revive", {"slot": index}),
            ),
        )
        for index in range(len(spec.team))
    ]


def _fault_counters() -> dict[str, int]:
    return {
        "swallowed": 0,
        "delayed_sent": 0,
        "vision_jitter": 0,
        "attack_failed": 0,
        "mid_switch_events": 0,
        "switch_stiff_swallowed": 0,
        "switch_swallowed": 0,
        "knockout_blocked": 0,
    }


class FaultInjectedSimWorld(SimWorld):
    """在确定性 SimWorld 基础上按固定随机种子注入吞输入、CD 延迟与视觉抖动。"""

    def __init__(
        self, spec: ScenarioSpec, profile: FaultProfile, *, rng: random.Random, scheduler: LoadedScheduler | None = None
    ) -> None:
        overrides: dict[str, Any] = {
            "partial_charge_returns_sent": profile.partial_charge_returns_sent,
            "zero_step_advance": profile.zero_step_advance,
        }
        if profile.switch_duration is not None:
            overrides["switch_duration"] = profile.switch_duration
        if profile.switch_stiffness > 0:
            overrides["switch_stiffness"] = profile.switch_stiffness
            overrides["switch_stiffness_mode"] = profile.switch_stiffness_mode
        if profile.switch_global_lock > 0:
            overrides["switch_global_lock"] = profile.switch_global_lock
        if profile.use_entry_cancel_frames:
            overrides["use_entry_cancel_frames"] = True
        if profile.exit_buff_delay:
            overrides["exit_buff_delay"] = True
        patched = replace(spec, **overrides)
        self.fault_profile = profile
        self._rng = rng
        self.fault_stats = _fault_counters()
        super().__init__(patched, scheduler=scheduler)

    def _handle_switch_stiffness(
        self,
        char: BaseChar,
        action_kind: str,
        detail: dict[str, Any] | None = None,
    ) -> bool:
        ok = super()._handle_switch_stiffness(char, action_kind, detail)
        self.fault_stats["switch_stiff_swallowed"] = self.switch_stiff_swallows
        return ok

    def _sync_vision_snapshots(self) -> None:
        if not hasattr(self.scheduler, "update_snapshot"):
            return
        if self.fault_profile.jitter_vision_prob > 0 and self._rng.random() < self.fault_profile.jitter_vision_prob:
            cur = self._cur_char().char_name
            key_map = self.loaded.vision_keys
            if cur in key_map:
                self.fault_stats["vision_jitter"] += 1
                self.scheduler.update_snapshot(key_map[cur], None)
                return
        super()._sync_vision_snapshots()

    def do_cast_skill(self, char: BaseChar, key: str, *, once: bool, settle: float = 0.35) -> SkillCastResult:
        from src.char.base_char import SkillCastResult

        self.check_flash_interrupt()
        if not self.is_skill_ready(char, key):
            return super().do_cast_skill(char, key, once=once, settle=settle)

        # 1. 按键被游戏吞掉 -> 不消耗资源，返回 NOT_SENT
        if self.fault_profile.swallow_prob > 0 and self._rng.random() < self.fault_profile.swallow_prob:
            self.fault_stats["swallowed"] += 1
            self._record("skill_swallowed", {"key": key, "once": once}, char_override=char.char_name)
            self.advance(0.12)
            return SkillCastResult.NOT_SENT

        # 2. 按键生效，但 HUD 熄灭慢于 settle 窗口 -> 返回 SENT（模拟“画面来不及确认”）
        result = super().do_cast_skill(char, key, once=once, settle=settle)
        if (
            once
            and result is SkillCastResult.CONFIRMED
            and self.fault_profile.delayed_cd_prob > 0
            and self._rng.random() < self.fault_profile.delayed_cd_prob
        ):
            self.fault_stats["delayed_sent"] += 1
            self.advance(self.fault_profile.delayed_cd_extra_sec)
            self._record("skill_delayed_cd", {"key": key}, char_override=char.char_name)
            return SkillCastResult.SENT
        return result

    def do_normal(self, char: BaseChar, *, count: int, interval: float | None, down_time: float | None = None) -> bool:
        if self.fault_profile.attack_fail_prob > 0 and self._rng.random() < self.fault_profile.attack_fail_prob:
            self.fault_stats["attack_failed"] += 1
            self._record("attack_failed", {"kind": "normal", "count": count}, char_override=char.char_name)
            self.advance(0.05)
            return False
        return super().do_normal(char, count=count, interval=interval, down_time=down_time)

    def do_hold(self, char: BaseChar, *, duration: float, settle: float) -> bool:
        if self.fault_profile.attack_fail_prob > 0 and self._rng.random() < self.fault_profile.attack_fail_prob:
            self.fault_stats["attack_failed"] += 1
            self._record(
                "attack_failed", {"kind": "hold", "duration": round(duration, 3)}, char_override=char.char_name
            )
            self.advance(0.05)
            return False
        return super().do_hold(char, duration=duration, settle=settle)

    def _switch_input_lost(self, target: BaseChar) -> bool:
        probability = self.fault_profile.switch_swallow_prob
        if probability > 0 and self._rng.random() < probability:
            self.fault_stats["switch_swallowed"] += 1
            return True
        return False

    def do_switch(self, target: BaseChar, *, post_action=None, abort_on_unexpected_switch: bool = False) -> BaseChar:
        if (
            target is not self._cur_char()
            and self.fault_profile.mid_switch_event_prob > 0
            and not self.combat.state.boss.broken
            and self._rng.random() < self.fault_profile.mid_switch_event_prob
        ):
            self.fault_stats["mid_switch_events"] += 1
            prev = self._cur_char()
            self.combat.emit("fuzz.stale_during_switch", source=prev)
            self.combat.set_boss(True)
            self.combat.emit("boss.broken")
        from src.combat.combat_events import PreemptBlockedError

        try:
            return super().do_switch(
                target, post_action=post_action, abort_on_unexpected_switch=abort_on_unexpected_switch
            )
        except PreemptBlockedError:
            if self._knocked_out(target):
                self.fault_stats["knockout_blocked"] += 1
            raise


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    pos = (len(ordered) - 1) * pct
    lo = int(pos)
    hi = min(lo + 1, len(ordered) - 1)
    frac = pos - lo
    return ordered[lo] * (1.0 - frac) + ordered[hi] * frac


def run_monte_carlo(
    spec: ScenarioSpec,
    profile: FaultProfile,
    *,
    runs: int = 10,
    scheduler: LoadedScheduler | None = None,
) -> dict[str, Any]:
    """用连续派生种子运行多轮故障注入仿真，汇总 DPS 分位与不变量违规。"""
    if runs < 1:
        raise ValueError("仿真轮数必须大于零")
    loaded = scheduler or load_scheduler()
    dps_list: list[float] = []
    empty_list: list[int] = []
    errors: list[str] = []
    violations: list[dict[str, Any]] = []
    totals = _fault_counters()

    for i in range(runs):
        trial_rng = random.Random(profile.seed + i * 9973)
        world = FaultInjectedSimWorld(spec, profile, rng=trial_rng, scheduler=loaded)
        try:
            res = world.run()
        except Exception as exc:
            errors.append(f"run#{i}: {type(exc).__name__}: {exc}")
            continue
        finally:
            for k, v in world.fault_stats.items():
                totals[k] += v
        dps_list.append(float(res["damage"]["dps"]))
        empty_list.append(int(res["summary"]["empty_visits"]))
        for vio in invariants.check_trace_invariants(res) + invariants.check_no_stale_break_r_locks(world.scheduler):
            violations.append({"run": i, "kind": vio.kind, "message": vio.message})

    mean_dps = sum(dps_list) / len(dps_list) if dps_list else 0.0
    return {
        "scenario": spec.name,
        "runs": runs,
        "ok_runs": len(dps_list),
        "errors": errors,
        "violations": violations,
        "fault_stats": totals,
        "dps": {
            "mean": round(mean_dps, 2),
            "min": round(min(dps_list), 2) if dps_list else 0.0,
            "p10": round(_percentile(dps_list, 0.10), 2),
            "p50": round(_percentile(dps_list, 0.50), 2),
            "p90": round(_percentile(dps_list, 0.90), 2),
            "max": round(max(dps_list), 2) if dps_list else 0.0,
        },
        "avg_empty_visits": round(sum(empty_list) / len(empty_list), 2) if empty_list else 0.0,
    }
