"""Replay frame observations and flag any inputs during blank frames or hidden HUDs."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from .engine import SimWorld
from .scenarios import ScenarioSpec
from .scheduler_loader import LoadedScheduler
from .trace import ACTION_KINDS

if TYPE_CHECKING:
    from src.char.base_char import BaseChar


@dataclass(frozen=True)
class FrameStep:
    """单帧观测快照（可由实机录屏抽取或测试手工构造）。"""

    dt: float = 0.06
    hud_visible: bool = True
    current_index: int | None = None
    boss_broken: bool = False
    skill_ready: dict[str, bool] | None = None
    flash_color: str = ""
    snapshots: dict[str, Any] = field(default_factory=dict)
    is_blank: bool = False


@dataclass(frozen=True)
class FrameReplayResult:
    inputs: tuple[dict[str, Any], ...]
    inputs_during_hidden_hud: tuple[dict[str, Any], ...]
    errors: tuple[str, ...]


class _FrameWorld(SimWorld):
    observation: FrameStep | None = None

    def is_skill_ready(self, char: BaseChar, key: str) -> bool:
        if not self.combat.state.hud_visible:
            return False
        observed = self.observation.skill_ready if self.observation else None
        if observed is not None and key in observed:
            return observed[key]
        return super().is_skill_ready(char, key)

    def observe(self, frame: FrameStep) -> None:
        self.observation = frame
        visible = frame.hud_visible and not frame.is_blank
        self.combat.state.hud_visible = visible
        if frame.current_index is not None and visible:
            self.combat.state.current_index = frame.current_index
        self.combat.set_boss(frame.boss_broken)
        if frame.flash_color in ("yellow", "red"):
            self.combat.emit(f"combat.flash_{frame.flash_color}", source=self._cur_char(), color=frame.flash_color)
        if hasattr(self.scheduler, "update_snapshot"):
            for key, value in frame.snapshots.items():
                self.scheduler.update_snapshot(key, value)
        if visible:
            self.step()
        elif hasattr(self.scheduler, "process_events"):
            self.scheduler.process_events()


def replay_frame_sequence(
    team: tuple[str, ...],
    frames: Sequence[FrameStep],
    *,
    scheduler: LoadedScheduler | None = None,
) -> FrameReplayResult:
    """逐帧驱动真实调度器并记录所有在 HUD 不可见/空帧期间产生的危险输入。"""
    total_dur = max(1.0, sum(max(0.0, f.dt) for f in frames) + 1.0)
    spec = ScenarioSpec(name="frame_replay", description="", team=team, duration=total_dur)
    world = _FrameWorld(spec, scheduler=scheduler)

    if hasattr(world.scheduler, "_opening"):
        world.scheduler._opening = False

    inputs: list[dict[str, Any]] = []
    hidden_inputs: list[dict[str, Any]] = []
    errors: list[str] = []

    for idx, frame in enumerate(frames):
        start = len(world.trace)
        try:
            world.observe(frame)
        except Exception as exc:
            errors.append(f"frame#{idx}: {type(exc).__name__}: {exc}")
        world.advance(max(0.0, frame.dt))
        # Inspect only events emitted on this observation, including callbacks on hidden frames.
        for entry in world.trace[start:]:
            if entry["kind"] not in ACTION_KINDS:
                continue
            action = {"t": entry["t"], "char": entry["char"], "kind": entry["kind"], **entry.get("detail", {})}
            inputs.append(action)
            if frame.is_blank or not frame.hud_visible:
                hidden_inputs.append(action)

    return FrameReplayResult(
        inputs=tuple(inputs),
        inputs_during_hidden_hud=tuple(hidden_inputs),
        errors=tuple(errors),
    )
