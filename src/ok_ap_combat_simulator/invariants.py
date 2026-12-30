"""检查条件求值副作用、破防锁、轨迹时间与未确认技能的结算。"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from .trace import ACTION_KINDS


@dataclass(frozen=True)
class InvariantViolation:
    kind: str
    message: str
    context: dict[str, Any]


def _safe_snapshot_value(val: Any) -> Any:
    if isinstance(val, (bool, int, float, str, type(None))):
        return val
    if isinstance(val, (list, tuple)):
        return tuple(_safe_snapshot_value(x) for x in val)
    if isinstance(val, dict):
        return tuple(sorted((str(k), _safe_snapshot_value(v)) for k, v in val.items()))
    return repr(val)


def snapshot_scheduler_state(scheduler: Any) -> dict[str, Any]:
    """采集调度器、队伍轴与各角色行为中容易发生状态泄漏/副作用的字段快照。"""
    combat = scheduler.combat
    axes_state: list[tuple[str, tuple[tuple[str, Any], ...]]] = []
    axes = getattr(scheduler, "axes", None)
    if axes is not None:
        for axis in getattr(axes, "axes", ()):
            fields = tuple(
                sorted(
                    (k, _safe_snapshot_value(v))
                    for k, v in vars(axis).items()
                    if isinstance(v, (bool, int, float, str, type(None)))
                    and (k == "_phase" or k.endswith(("_active", "_epoch", "_stays", "_extends", "_mode")))
                )
            )
            axes_state.append((axis.__class__.__name__, fields))

    behaviors_state: list[tuple[int, str, tuple[tuple[str, Any], ...]]] = []
    for char in combat.chars:
        if hasattr(scheduler, "behavior_for"):
            beh = scheduler.behavior_for(char)
            fields = tuple(
                sorted(
                    (k, _safe_snapshot_value(v))
                    for k, v in vars(beh).items()
                    if isinstance(v, (bool, int, float, str, type(None)))
                    and ("casted" in k or "stays" in k or "extends" in k or "chain" in k or "pursuit" in k)
                )
            )
            behaviors_state.append((char.index, char.char_name, fields))

    timers = getattr(combat.state, "timers", None)
    timer_items: tuple[Any, ...] = ()
    if timers is not None and hasattr(timers, "_deadlines"):
        timer_items = tuple(sorted((repr(k), round(float(v), 6)) for k, v in timers._deadlines.items()))

    return {
        "current_index": combat.state.current_index,
        "broken": combat.state.boss.broken,
        "axes": tuple(axes_state),
        "behaviors": tuple(behaviors_state),
        "timers": timer_items,
    }


def check_pure_conditions(
    scheduler: Any,
    *,
    events: Iterable[str] = ("boss.broken", "role.dps_done"),
) -> list[InvariantViolation]:
    """验证 `has_useful_turn`、`can_execute_role_turn`、`ActionStep.condition` 和规则条件无副作用。"""
    violations: list[InvariantViolation] = []
    combat = scheduler.combat
    current = combat.get_current_char()
    if current is None:
        return violations

    def _check(label: str, fn) -> None:
        before = snapshot_scheduler_state(scheduler)
        first = bool(fn())
        after_first = snapshot_scheduler_state(scheduler)
        second = bool(fn())
        after_second = snapshot_scheduler_state(scheduler)
        if after_first != before or after_second != after_first:
            diff_keys = [k for k in before if before[k] != after_first[k] or after_first[k] != after_second[k]]
            violations.append(
                InvariantViolation(
                    kind="impure_condition",
                    message=f"{label} 在求值时修改了状态: {diff_keys}",
                    context={"label": label, "diff_keys": diff_keys},
                )
            )
        if first != second:
            violations.append(
                InvariantViolation(
                    kind="nondeterministic_condition",
                    message=f"{label} 连续两次求值结果不一致 ({first} != {second})",
                    context={"label": label, "first": first, "second": second},
                )
            )

    if hasattr(scheduler, "behavior_for"):
        for char in combat.chars:
            beh = scheduler.behavior_for(char)
            _check(f"{char.char_name}.has_useful_turn", beh.has_useful_turn)
            _check(f"{char.char_name}.can_execute_role_turn", beh.can_execute_role_turn)

    queue = getattr(scheduler, "_action_queue", None)
    if queue is not None and hasattr(scheduler, "behavior_for"):
        beh = scheduler.behavior_for(current)
        for entry in list(getattr(queue, "_steps", ())):
            if entry.step.condition is not None:
                _check(f"step:{entry.step.name}.condition", lambda s=entry.step, b=beh: s.condition(combat, b))

    rules = getattr(scheduler, "_axis_rules", ())
    if rules:
        from src.combat.combat_events import CombatEvent

        now = combat.state.clock.now
        for ev_name in events:
            ev = CombatEvent(ev_name, current.index, now, {})
            for rule in rules:
                if not rule.enabled or rule.condition is None:
                    continue
                spec = rule.event
                matches = (spec in ("*", ev_name)) if isinstance(spec, str) else ("*" in spec or ev_name in spec)
                if not matches:
                    continue
                if rule.source_index is not None and rule.source_index != current.index:
                    continue
                _check(f"rule:{rule.name}({ev_name}).condition", lambda r=rule, e=ev: r.condition(combat, e))

    return violations


def check_no_stale_break_r_locks(scheduler: Any) -> list[InvariantViolation]:
    """当队列为空或已无对应清理步时，触发 `broken_to_core` 复核不应被残留 `*_break_r_active` 阻断。"""
    violations: list[InvariantViolation] = []
    axes = getattr(scheduler, "axes", None)
    if axes is None:
        return violations
    queue = getattr(scheduler, "_action_queue", None)
    queued_names = {entry.step.name for entry in getattr(queue, "_steps", ())} if queue is not None else set()

    for axis in getattr(axes, "axes", ()):
        lock_attrs = tuple(
            attr for attr in vars(axis) if attr.endswith("_break_r_active") and isinstance(getattr(axis, attr), bool)
        )
        for attr in lock_attrs:
            if not getattr(axis, attr, False):
                continue
            has_clear = any(name.startswith("clear_") and "break_r" in name for name in queued_names)
            if has_clear:
                continue
            # 若当前已在主 C（非破防抢占来源），`broken_to_core` 会因 `not core.is_current_char` 短路，
            # 属于惰性失效而非阻塞；仅在非主 C 且队列无清理步时核验 `broken_to_core` 会自动清除残留锁。
            core = getattr(axis, "_core", None)
            if core is not None and core.is_current_char:
                continue
            broken = scheduler.combat.state.boss.broken
            rules = getattr(scheduler, "_axis_rules", ())
            from src.combat.combat_events import CombatEvent

            ev = CombatEvent("boss.broken", scheduler.combat.state.current_index, scheduler.combat.state.clock.now, {})
            for rule in rules:
                if rule.name.endswith("broken_to_core") and rule.condition is not None:
                    rule.condition(scheduler.combat, ev)
            if getattr(axis, attr, False):
                violations.append(
                    InvariantViolation(
                        kind="stale_break_r_lock",
                        message=f"{axis.__class__.__name__}.{attr} 在无清理步时仍未失效 (broken={broken})",
                        context={"axis": axis.__class__.__name__, "attr": attr, "broken": broken},
                    )
                )
    return violations


def check_trace_invariants(result: dict[str, Any]) -> list[InvariantViolation]:
    """检查单次仿真轨迹的基本不变量。"""
    violations: list[InvariantViolation] = []
    trace = result.get("trace", ())
    duration = float(result.get("summary", {}).get("duration", 0.0))

    team = result.get("team", ())
    knocked_out: set[str] = set()
    prev_t = -1.0
    for idx, entry in enumerate(trace):
        kind = entry.get("kind")
        detail = entry.get("detail", {})
        if kind == "world" and detail.get("event") in ("knockout", "revive"):
            name = team[detail["slot"]]
            if detail["event"] == "knockout":
                knocked_out.add(name)
            else:
                knocked_out.discard(name)
        external = kind == "world" and detail.get("event") == "external_switch"
        if knocked_out and (
            (entry.get("char") in knocked_out and (kind == "switch" or kind in ACTION_KINDS))
            or (external and team[detail["slot"]] in knocked_out)
        ):
            violations.append(
                InvariantViolation(
                    "knocked_out_action", f"倒地期间角色入场或出招: {entry}", {"idx": idx, "entry": entry}
                )
            )
        t = float(entry.get("t", 0.0))
        if t + 1e-9 < prev_t:
            violations.append(
                InvariantViolation(
                    kind="time_regression",
                    message=f"trace[{idx}] 时间倒退: {t} < {prev_t}",
                    context={"idx": idx, "entry": entry},
                )
            )
        prev_t = t
        if t > duration + 1e-6:
            violations.append(
                InvariantViolation(
                    kind="time_overflow",
                    message=f"trace[{idx}] 超过仿真时长: {t} > {duration}",
                    context={"idx": idx, "duration": duration},
                )
            )
        if entry.get("kind") in ("skill_sent_unconfirmed", "switch_stiff_swallow"):
            # 确认同一时间戳同一角色没有同时记成资源已结算的 skill / skill_once
            key = entry.get("detail", {}).get("key")
            for other in trace[idx + 1 : idx + 3]:
                if (
                    other.get("t") == entry.get("t")
                    and other.get("char") == entry.get("char")
                    and other.get("kind") in ("skill", "skill_once")
                    and (key is None or other.get("detail", {}).get("key") == key)
                ):
                    violations.append(
                        InvariantViolation(
                            kind="unconfirmed_skill_settled"
                            if entry.get("kind") == "skill_sent_unconfirmed"
                            else "stiff_swallowed_skill_settled",
                            message=f"未确认/僵直吞键技能被重复结算: {entry} / {other}",
                            context={"sent": entry, "settled": other},
                        )
                    )
    return violations
