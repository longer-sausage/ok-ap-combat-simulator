"""Run OK-AP combat on a deterministic, offline clock."""

from __future__ import annotations

import hashlib
import inspect
import json
from collections import Counter, defaultdict
from typing import TYPE_CHECKING, Any

from .scenarios import ScenarioSpec
from .scheduler_loader import LoadedScheduler, load_scheduler
from .trace import extract_empty_visits

if TYPE_CHECKING:
    from src.char.base_char import BaseChar, SkillCastResult


class SimWorld:
    """Run a single scenario with isolated scheduler, character and resource state."""

    def __init__(self, spec: ScenarioSpec, *, scheduler: LoadedScheduler | None = None) -> None:
        # The selected checkout must be bound before importing any OK-AP types.
        self.loaded = scheduler or load_scheduler()
        from ._runtime import SimCombat, SimTask
        from .resources import Resources

        self.spec = spec
        self.now: float = 0.0
        self.trace: list[dict[str, Any]] = []
        self.field_time: dict[str, float] = defaultdict(float)
        self.action_counts: dict[str, Counter[str]] = defaultdict(Counter)
        self.skill_casts: dict[str, Counter[str]] = defaultdict(Counter)
        self.switch_count: int = 0
        self._field_epoch = 0
        self.switch_stiff_swallows: int = 0
        self.rotation_chars: list[str] = []
        self._last_phase: str = ""
        self._step_count: int = 0

        # 角色冷却、技能尝试计数、专属视觉资源仿真状态
        self._skill_ready_at: dict[tuple[int, str], float] = {}
        self._cast_attempts: Counter[tuple[str, str]] = Counter()
        self._forced_blocked_slots: dict[int, float] = {}
        self._switch_stiff_until: float = -1.0
        self._switch_global_lock_until: float = -1.0
        self._dynamic_break_until: float = -1.0
        self._pending_flash_preempt: str | None = None
        # 时间轴游标
        self._timeline = sorted(spec.timeline, key=lambda e: e.at)
        self._timeline_idx = 0

        self.task = SimTask(self)
        self.combat = SimCombat(self)
        self.resources = Resources(spec, self.combat.state.element_marks)
        if spec.initial_boss_broken:
            self.combat.emit("boss.broken")

        self.scheduler = self.loaded.scheduler_cls(self.combat)
        if not callable(getattr(self.scheduler, "step", None)):
            raise TypeError(f"{self.loaded.label} 缺少离线仿真所需的 step() 方法")
        self.combat._scheduler = self.scheduler
        step_params = inspect.signature(self.scheduler.step).parameters
        self._step_accepts_frame = "frame" in step_params or any(
            p.kind is inspect.Parameter.VAR_KEYWORD for p in step_params.values()
        )
        if hasattr(self.scheduler, "policy"):
            self.combat.state.policy = self.scheduler.policy
        if hasattr(self.scheduler, "reload_axis_rules"):
            self.scheduler.reload_axis_rules()
        self.rotation_chars.append(self.spec.team[0])
        self._sync_vision_snapshots()

    def _cur_char(self) -> BaseChar:
        ch = self.combat.get_current_char()
        assert ch is not None
        return ch

    def _cur_phase(self) -> str:
        axes = getattr(self.scheduler, "axes", None)
        if axes is not None and getattr(axes, "axes", None):
            return getattr(axes.axes[0], "_phase", "")
        return ""

    def _record(self, kind: str, detail: dict[str, Any], *, char_override: str | None = None) -> None:
        ch = self._cur_char()
        char_name = char_override if char_override is not None else ch.char_name
        entry: dict[str, Any] = {
            "t": round(self.now, 3),
            "char": char_name,
            "kind": kind,
        }
        if detail:
            entry["detail"] = detail
        self.trace.append(entry)
        self._check_phase_change()

    def _check_phase_change(self) -> None:
        phase = self._cur_phase()
        if phase != self._last_phase:
            self._last_phase = phase
            self.trace.append(
                {
                    "t": round(self.now, 3),
                    "char": self._cur_char().char_name,
                    "kind": "phase",
                    "detail": {"phase": phase},
                }
            )

    def _fire_due_timeline_events(self) -> None:
        while self._timeline_idx < len(self._timeline) and self._timeline[self._timeline_idx].at <= self.now + 1e-9:
            ev = self._timeline[self._timeline_idx]
            self._timeline_idx += 1
            if ev.kind in ("external_switch", "knockout", "revive", "block_switch"):
                slot = int(ev.payload["slot"])
                if not 0 <= slot < len(self.combat.chars):
                    raise ValueError(f"无效角色槽位: {slot}")
            if ev.kind == "boss_broken":
                self.resources.damage.boss(True)
                was = self.combat.state.boss.broken
                self.combat.set_boss(True)
                self._record("world", {"event": "boss_broken"}, char_override="*")
                if not was:
                    self.combat.emit("boss.broken")
            elif ev.kind == "boss_recover":
                self.resources.damage.boss(False)
                self.combat.set_boss(False)
                self._record("world", {"event": "boss_recover"}, char_override="*")
            elif ev.kind == "marks":
                for k, v in ev.payload.items():
                    self.combat.state.element_marks[k] = int(v)
                self._record("world", {"event": "marks", "values": dict(ev.payload)}, char_override="*")
            elif ev.kind in ("flash_yellow", "flash_red"):
                color = "yellow" if ev.kind == "flash_yellow" else "red"
                self._record("world", {"event": ev.kind}, char_override="*")
                self.combat.emit(f"combat.flash_{color}", source=self._cur_char(), color=color)
                if ev.payload.get("preempt", True):
                    self._pending_flash_preempt = color
            elif ev.kind == "external_switch":
                target = self.combat.chars[slot]
                if self._knocked_out(target):
                    raise ValueError(f"外部切人目标已倒地: {target.char_name}")
                previous = self._cur_char()
                if previous is not target:
                    self._change_slot(previous, target)
                    self._record("world", {"event": ev.kind, "slot": target.index}, char_override="*")
                    self._sync_vision_snapshots()
            elif ev.kind in ("knockout", "revive"):
                # 时间轴描述实机观测。前台角色倒地时，由 external_switch 明确接替者。
                if ev.kind == "knockout" and slot == self.combat.state.current_index:
                    raise ValueError("出战角色倒地时，请在同一时刻先用 external_switch 指定接替者")
                self.combat.state.slots[slot].knocked_out = ev.kind == "knockout"
                self._record("world", {"event": ev.kind, "slot": slot}, char_override="*")
            elif ev.kind == "block_switch":
                until = self.now + float(ev.payload["duration"])
                self._forced_blocked_slots[slot] = max(self._forced_blocked_slots.get(slot, 0.0), until)
                self._record(
                    "world", {"event": "block_switch", "slot": slot, "until": round(until, 3)}, char_override="*"
                )

    def do_click(self, *, down_time: float = 0.05) -> bool:
        self.check_flash_interrupt()
        if not self._handle_switch_stiffness(self._cur_char(), "click"):
            return False
        if self._cur_char().char_name == "Ruby":
            self.resources.normal("Ruby")
            self.action_counts["Ruby"]["click"] += 1
            self._record("click", {"ammo": self.resources.ammo, "infinite": self.resources.active("infinite")})
        self.advance(down_time)
        if down_time <= 0:
            self._sync_vision_snapshots()
        self.check_flash_interrupt()
        return True

    def advance(self, dt: float) -> None:
        if dt <= 0:
            return
        end = self.now + dt
        # 在事件发生时刻更新状态。只有可中断动作的检查点才会交还控制权。
        self._fire_due_timeline_events()
        while self.now < end:
            stop = end
            if self._timeline_idx < len(self._timeline):
                stop = min(end, self._timeline[self._timeline_idx].at)
            self.field_time[self._cur_char().char_name] += stop - self.now
            self.now = stop
            self.resources.advance(stop)
            self.combat.state.clock.advance(frozen=False)
            self.combat.state.timers.tick()
            self._fire_due_timeline_events()
            self._check_dynamic_break()
        self._sync_vision_snapshots()

    def _check_dynamic_break(self) -> None:
        if not self.spec.dynamic_boss_break:
            return
        if not self.combat.state.boss.broken and self.resources.stagger >= self.spec.boss_stagger_max - 1e-9:
            self.resources.stagger = 0.0
            self.resources.dynamic_breaks += 1
            self._dynamic_break_until = self.now + self.spec.boss_break_duration
            self.combat.set_boss(True)
            self.resources.damage.boss(True)
            self.combat.emit("boss.broken")
            self._record(
                "world",
                {"event": "boss_broken", "source": "stagger", "until": round(self._dynamic_break_until, 3)},
                char_override="*",
            )
        elif (
            self.combat.state.boss.broken
            and self._dynamic_break_until > 0
            and self.now >= self._dynamic_break_until - 1e-9
        ):
            self._dynamic_break_until = -1.0
            self.combat.set_boss(False)
            self.resources.damage.boss(False)
            self.combat.emit("boss.recover")
            self._record("world", {"event": "boss_recover", "source": "stagger"}, char_override="*")

    def check_flash_interrupt(self) -> None:
        if self._pending_flash_preempt is not None:
            from src.combat.combat_events import FlashDefensePreempted, InterruptKind

            color = self._pending_flash_preempt
            self._pending_flash_preempt = None
            if not self.combat.is_interrupt_blocked(InterruptKind.PREEMPT):
                self._record("flash_preempt", {"color": color})
                raise FlashDefensePreempted

    def _sync_vision_snapshots(self) -> None:
        if not hasattr(self.scheduler, "update_snapshot"):
            return
        cur = self._cur_char().char_name
        keys = self.loaded.vision_keys
        if cur == "MinamotoChiyo":
            self.scheduler.update_snapshot(keys[cur], self.resources.fire)
        elif cur == "Ruby":
            self.scheduler.update_snapshot(keys[cur], self.resources.ammo)
        elif cur == "TushanXiaoyu":
            from src.image.xiaoyu_fan import FanReading

            if self.resources.active("bond"):
                angle = round(min(56.0, 6 * (self.resources.until["bond"] - self.now)), 2)
                self.scheduler.update_snapshot(keys[cur], FanReading(angle=angle, lit=True))
            else:
                self.scheduler.update_snapshot(keys[cur], FanReading(angle=60.0, lit=False))

    def is_skill_ready(self, char: BaseChar, key: str) -> bool:
        if not self.resources.ready(char.char_name, key):
            return False
        ready_at = self._skill_ready_at.get((char.index, key), -1.0)
        return self.now >= ready_at - 1e-9

    def _advance_on_field(self, dt: float) -> bool:
        """同一动作内即使原角色重新上场，之前的蓄力、连击和预输入也已中断。"""
        epoch = self._field_epoch
        self.advance(dt)
        return self._field_epoch == epoch

    def _handle_switch_stiffness(
        self,
        char: BaseChar,
        action_kind: str,
        detail: dict[str, Any] | None = None,
    ) -> bool:
        """处理切人后僵直窗口：按 wait / pre_input / swallow 模式推进或吞键。"""
        if char is not self._cur_char():
            return False
        rem = self._switch_stiff_until - self.now
        if rem <= 1e-9:
            return True
        mode = self.spec.switch_stiffness_mode
        wait = mode == "wait"
        if mode == "pre_input":
            from .game_data import timings

            wait = rem <= float(timings().get("pre_input", 0.35)) + 1e-9
        if wait:
            uninterrupted = self._advance_on_field(rem)
            self.check_flash_interrupt()
            return uninterrupted
        # swallow 模式，或 pre_input 窗口尚未打开时吞掉本次输入
        self.switch_stiff_swallows += 1
        payload: dict[str, Any] = {"action": action_kind, "remaining": round(rem, 3)}
        if detail:
            payload.update(detail)
        self._record("switch_stiff_swallow", payload, char_override=char.char_name)
        self.advance(min(rem, 0.08))
        self.check_flash_interrupt()
        return False

    def do_cast_skill(self, char: BaseChar, key: str, *, once: bool, settle: float = 0.35) -> SkillCastResult:
        from src.char.base_char import SkillCastResult

        from .game_data import skill_frame

        self.check_flash_interrupt()
        if not self._handle_switch_stiffness(char, "skill", {"key": key, "once": once}):
            return SkillCastResult.NOT_SENT
        self._cast_attempts[(char.char_name, key)] += 1
        attempt = self._cast_attempts[(char.char_name, key)]
        if (char.char_name, key, attempt) in self.spec.fail_skill_once:
            self._record("skill_fail", {"key": key, "once": once, "attempt": attempt}, char_override=char.char_name)
            self.advance(0.15)
            return SkillCastResult.NOT_SENT
        if not self.is_skill_ready(char, key):
            self._record(
                "skill_cd_skip",
                {"key": key, "once": once, **self._status(char.char_name)},
                char_override=char.char_name,
            )
            return SkillCastResult.NOT_SENT

        if (char.char_name, key, attempt) in self.spec.unconfirmed_skill_once:
            self._record(
                "skill_sent_unconfirmed",
                {"key": key, "once": once, "attempt": attempt},
                char_override=char.char_name,
            )
            self.advance(max(0.20, settle if once else 0.35))
            return SkillCastResult.SENT

        if key in self.spec.skill_cooldowns and key != "e":
            self._skill_ready_at[(char.index, key)] = self.now + self.spec.skill_cooldowns[key]
        name = char.char_name
        self.skill_casts[name][key] += 1
        self.action_counts[name][f"skill:{key}"] += 1
        cast_start = self.now
        self.resources.cast(name, key)
        self._check_dynamic_break()
        self._record("skill_once" if once else "skill", {"key": key, **self._status(name)}, char_override=name)
        cast_dt = max(0.20, settle if once else 0.35)
        if self.spec.use_skill_frames and key in ("e", "r"):
            sf = skill_frame(name, key)
            cancel_at = float(sf.get("cancel_at", 0.0))
            if cancel_at > 0:
                cast_dt = max(cast_dt, cancel_at)
        if self.spec.r_cutscene_lock and key == "r":
            cutscene_sec = float(skill_frame(name, "r").get("cutscene_sec", 0.0))
            if cutscene_sec > 0:
                self._switch_global_lock_until = max(self._switch_global_lock_until, cast_start + cutscene_sec)
        self.advance(cast_dt)
        if self.spec.partial_charge_returns_sent and key == "e" and self.resources.charges(name) > 0:
            return SkillCastResult.SENT
        return SkillCastResult.CONFIRMED

    def _status(self, name):
        r = self.resources
        status = {
            "energy": round(r.energy[name], 2),
            "charges": r.charges(name),
            "marks": {k: v for k, v in r.marks.items() if v},
        }
        if name == "MinamotoChiyo":
            status["fire"] = r.fire
        if name == "Ruby":
            status["ammo"] = r.ammo
        if name == "Shalle":
            status["courage"] = r.active("courage")
        return status

    def do_normal(self, char: BaseChar, *, count: int, interval: float | None, down_time: float | None = None) -> bool:
        self.check_flash_interrupt()
        if not self._handle_switch_stiffness(char, "normal", {"count": count}):
            return False
        # 非零间隔沿用基准的整段估时；零间隔攻击仍消耗按键时长。
        step_dt = interval if interval is not None else 0.22
        if step_dt == 0:
            step_dt = char.ATTACK_DOWN_TIME if down_time is None else down_time
        detail = {"count": 0, **({"interval": round(interval, 3)} if interval is not None else {})}
        self._record("normal", detail, char_override=char.char_name)
        from .game_data import skill_frame

        step_secs = (
            skill_frame(char.char_name, "normal").get("step_secs")
            if (self.spec.use_skill_frames and interval is None)
            else None
        )
        for _ in range(count):
            detail["count"] += 1
            self.action_counts[char.char_name]["normal"] += 1
            seg_idx = self.resources.combo
            self.resources.normal(char.char_name)
            self._check_dynamic_break()
            dt = step_secs[seg_idx % len(step_secs)] if step_secs else step_dt
            if not self._advance_on_field(dt):
                return False
        self.check_flash_interrupt()
        return True

    def do_hold(self, char: BaseChar, *, duration: float, settle: float) -> bool:
        self.check_flash_interrupt()
        if not self._handle_switch_stiffness(char, "hold", {"duration": round(duration, 3)}):
            return False
        self.action_counts[char.char_name]["hold"] += 1
        self._record(
            "hold",
            {"duration": round(duration, 3), "settle": round(settle, 3)},
            char_override=char.char_name,
        )
        if not self._advance_on_field(duration):
            return False
        before = self.resources.stats.copy()
        self.resources.hold(char.char_name, duration)
        for outcome in self.resources.stats - before:
            self._record("hit", {"result": outcome, **self._status(char.char_name)})
        self.advance(settle)
        self.check_flash_interrupt()
        return True

    def do_simple(self, char: BaseChar, kind: str, dt: float) -> bool:
        self.check_flash_interrupt()
        if char is not self._cur_char():
            return False
        self.action_counts[char.char_name][kind] += 1
        self._record(kind, {}, char_override=char.char_name)
        self.advance(dt)
        return True

    def switch_cooldown_remaining(self, char: BaseChar) -> float:
        blocked = self._forced_blocked_slots.get(char.index, -1.0) - self.now
        global_lock = self._switch_global_lock_until - self.now
        last = self.combat.slot_state(char).last_switch_time
        cooldown = self.combat.switch_cd - (self.now - last) if last >= 0 else 0.0
        return max(0.0, blocked, global_lock, cooldown)

    def _knocked_out(self, char: BaseChar) -> bool:
        # 较早的 OK-AP 版本在首条倒地事件前没有这个字段。
        return getattr(self.combat.slot_state(char), "knocked_out", False)

    def _switch_input_lost(self, target: BaseChar) -> bool:
        return False

    def _advance_switch(self, until: float, target: BaseChar) -> None:
        """停在可能改变出战者或目标可用性的第一条事件上，交给切人循环复核。"""
        for i in range(self._timeline_idx, len(self._timeline)):
            event = self._timeline[i]
            if event.at >= until:
                break
            if (event.kind == "external_switch" and int(event.payload["slot"]) != self._cur_char().index) or (
                event.kind in ("block_switch", "knockout") and int(event.payload["slot"]) == target.index
            ):
                until = event.at
                break
        self.advance(until - self.now)

    def do_switch(
        self,
        target: BaseChar,
        *,
        post_action=None,
        abort_on_unexpected_switch: bool = False,
    ) -> BaseChar:
        from src.combat.combat import SwitchTimeoutException
        from src.combat.combat_events import PreemptBlockedError

        initial_epoch = self._field_epoch
        deadline = self.now + self.combat.switch_char_time_out
        self._fire_due_timeline_events()
        while True:
            prev = self._cur_char()
            if prev is target:
                if post_action is not None:
                    post_action(target)
                return target
            if abort_on_unexpected_switch and self._field_epoch != initial_epoch:
                return prev
            if self._knocked_out(target):
                self._record("switch_blocked", {"to": target.char_name, "reason": "knockout"})
                raise PreemptBlockedError(f"Cannot switch to knocked-out {target.char_name}")
            if self.now >= deadline - 1e-9:
                self._record("switch_timeout", {"to": target.char_name})
                raise SwitchTimeoutException(f"failed switch chars {prev} -> {target}")
            available = max(self._switch_global_lock_until, self._forced_blocked_slots.get(target.index, -1.0))
            if available > self.now + 1e-9:
                self._advance_switch(min(available, deadline), target)
                continue
            if self._switch_input_lost(target):
                self._record("switch_swallowed", {"to": target.char_name})
                # 即使外部调度器把按键间隔设为零，仍需等到下一帧才能复核。
                retry = max(self.combat.switch_key_interval, 1 / 60)
                self._advance_switch(min(self.now + retry, deadline), target)
                continue
            # 同一时刻可记录多次换人。原角色重新入场也不能沿用上次按键的确认。
            sent_epoch = self._field_epoch
            confirm_at = self.now + self.spec.switch_duration
            self._advance_switch(min(confirm_at, deadline), target)
            if self._field_epoch != sent_epoch or self.now < confirm_at - 1e-9 or self._knocked_out(target):
                continue
            if self._forced_blocked_slots.get(target.index, -1.0) <= self.now + 1e-9:
                break
        # 还原真实 Combat.switch_to 在确认目标前仍触发帧回调/事件处理的行为。
        if hasattr(self.scheduler, "process_events") and bool(self.combat.state.events):
            self.scheduler.process_events()
        stiffness = self._change_slot(prev, target)
        self.switch_count += 1
        if post_action is not None:
            post_action(target)
        detail: dict[str, Any] = {"from": prev.char_name, "to": target.char_name, "phase": self._cur_phase()}
        if stiffness > 1e-9:
            detail["stiffness"] = round(stiffness, 3)
        self._record("switch", detail, char_override=target.char_name)
        self._sync_vision_snapshots()
        return target

    def _change_slot(self, prev: BaseChar, target: BaseChar) -> float:
        self.combat.state.set_current(target.index, self.now)
        self._field_epoch += 1
        self.rotation_chars.append(target.char_name)
        self.combat.state.timers.clear_prefix(("action", prev.index))
        self.combat.state.events.drop_source(prev.index)
        self.combat.state.pending_preempt = None
        triggered = self.resources.switch(prev.char_name, target.char_name)
        stiffness = max(0.0, self.spec.switch_stiffness)
        if self.spec.use_entry_cancel_frames and triggered.get("entry"):
            from .game_data import switch_frame

            cancel_at = float(switch_frame(target.char_name, "entry").get("cancel_at", 0.0))
            if cancel_at > self.spec.switch_duration:
                stiffness = max(stiffness, cancel_at - self.spec.switch_duration)
        self._switch_stiff_until = (self.now + stiffness) if stiffness > 1e-9 else -1.0
        self._switch_global_lock_until = (
            (self.now + self.spec.switch_global_lock) if self.spec.switch_global_lock > 1e-9 else -1.0
        )
        return stiffness

    def step(self) -> None:
        """Run one visible frame, including schedulers with no frame argument."""
        if self._step_accepts_frame:
            self.scheduler.step(frame=object())
        else:
            self.scheduler.step()

    def run(self) -> dict[str, Any]:
        self._fire_due_timeline_events()
        idle_steps = 0
        while self.now < self.spec.duration and self._step_count < self.spec.max_steps:
            self._step_count += 1
            before = self.now
            self._sync_vision_snapshots()
            self.step()
            self._check_phase_change()
            # 若本拍仅做等待/跳过未推进时间，按 zero_step_advance 帧步进防止空转
            if self.now == before:
                idle_steps += 1
                if self.spec.zero_step_advance > 0:
                    self.advance(self.spec.zero_step_advance)

        if self.now < self.spec.duration:
            raise RuntimeError(f"{self.spec.name}: 达到步数上限，仅回放到 {self.now:.3f}s")
        canonical_events = json.dumps(self.trace, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        digest = hashlib.sha256(canonical_events.encode("utf-8")).hexdigest()[:16]
        axes = getattr(self.scheduler, "axes", None)
        axis_name = (
            axes.axes[0].__class__.__name__ if axes is not None and axes.axes else self.scheduler.__class__.__name__
        )
        return {
            "scenario": self.spec.name,
            "description": self.spec.description,
            "team": list(self.spec.team),
            "axis": axis_name,
            "summary": {
                "duration": round(self.now, 3),
                "steps": self._step_count,
                "idle_steps": idle_steps,
                "resources": dict(self.resources.stats),
                "empty_visits": len(extract_empty_visits(self.trace)),
                "switches": self.switch_count,
                "rotation": self.rotation_chars,
                "field_time": {k: round(v, 3) for k, v in sorted(self.field_time.items())},
                "skill_casts": {k: dict(sorted(v.items())) for k, v in sorted(self.skill_casts.items())},
                "trace_len": len(self.trace),
                "digest": digest,
            },
            "trace": self.trace,
            "damage": self.resources.damage.report(),
        }
