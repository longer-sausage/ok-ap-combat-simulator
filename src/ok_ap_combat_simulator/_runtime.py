"""OK-AP adapters. Import only after the chosen checkout has been bound."""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterator
from functools import cache
from types import SimpleNamespace
from typing import TYPE_CHECKING

from src.char.base_char import BaseChar, SkillCastResult
from src.combat.combat import Combat
from src.combat.combat_state import BossState, CombatState, SlotState

if TYPE_CHECKING:
    from .engine import SimWorld


class _Mouse:
    """Track holds locally so a simulated action can never reach the desktop."""

    def __init__(self) -> None:
        self.pressed: set[str] = set()

    def mouse_down(self, key: str) -> bool:
        self.pressed.add(key)
        return True

    def mouse_up(self, key: str) -> bool:
        self.pressed.discard(key)
        return True


class SimTask:
    """Minimal task API used by OK-AP's combat code, driven entirely by virtual time."""

    def __init__(self, world: SimWorld) -> None:
        self.world = world
        self.executor = SimpleNamespace(nullable_frame=object, interaction=_Mouse())
        self.logger = logging.getLogger(__name__)
        self.info: dict[str, object] = {}

    def info_set(self, key: str, value: object) -> None:
        self.info[key] = value

    def log_error(self, message: str, *, notify: bool = False) -> None:
        self.logger.error(message)

    def active_time(self) -> float:
        return self.world.now

    def sleep(self, seconds: float) -> None:
        self.world.advance(seconds)

    def click(self, *, down_time: float = 0.05) -> bool:
        return self.world.do_click(down_time=down_time)

    def loop(self, time_out: float, *, raise_if_time_out=True, yield_frame: bool = True) -> Iterator[object | None]:
        deadline = self.world.now + max(0.0, time_out)
        while self.world.now < deadline - 1e-9:
            self.world.advance(min(0.06, deadline - self.world.now))
            self.world.check_flash_interrupt()
            yield object() if yield_frame else None
        if raise_if_time_out is True:
            raise TimeoutError("Loop time out.")
        if raise_if_time_out:
            raise raise_if_time_out


class SimCombat(Combat):
    """Use the real combat state, replacing only input, capture and wall-clock operations."""

    def __init__(self, world: SimWorld) -> None:
        super().__init__(world.task, meta=world.loaded.meta)
        self.world = world
        spec = world.spec
        self.switch_cd = spec.switch_cd
        self.chars = [make_sim_char(self, i, name, world) for i, name in enumerate(spec.team)]
        self.state = CombatState(
            active=True,
            hud_visible=True,
            current_index=0,
            slots=tuple(SlotState() for _ in spec.team),
        )
        self.state.clock.bind(world.task.active_time)
        self.state.clock.reset()
        self.set_boss(spec.initial_boss_broken)
        self.state.element_marks.update(spec.initial_marks)
        # Flash interrupts come from the timeline. Keep the scheduler's preemption path enabled.
        self.flash_monitor = SimpleNamespace(is_stopped=True)

    def set_boss(self, broken: bool) -> None:
        self.state.boss = BossState(present=True, broken=broken)

    def update_state(self, frame=None) -> BaseChar | None:
        # World.advance has already updated the state. Placeholder frames contain no pixels.
        return self.get_current_char()

    def sleep(self, seconds: float, check_combat: bool = True) -> None:
        self.world._record("sleep", {"sec": round(seconds, 3)})
        self.world.advance(seconds)

    def switch_cooldown_remaining(self, char: BaseChar) -> float:
        return self.world.switch_cooldown_remaining(char)

    def on_switch_cooldown(self, char: BaseChar) -> bool:
        return self.switch_cooldown_remaining(char) > 1e-9

    def switch_to(
        self,
        target: BaseChar,
        post_action: Callable[[BaseChar], object] | None = None,
        *,
        abort_on_unexpected_switch: bool = False,
    ) -> BaseChar:
        return self.world.do_switch(
            target, post_action=post_action, abort_on_unexpected_switch=abort_on_unexpected_switch
        )


class _SimCharMixin(BaseChar):
    """拦截硬件输入与视觉 HUD 查询的确定性仿真混入，保留真实角色类的全部专属方法。"""

    def __init__(self, combat: Combat, index: int, char_name: str, world: SimWorld) -> None:
        super().__init__(combat, index, char_name)
        self._world = world

    def check_combat(self) -> None:
        self._world.check_flash_interrupt()

    def action_frames(self, time_out: float):
        end = self._world.now + max(0.0, time_out)
        while self._world.now <= end + 1e-9:
            self.check_combat()
            if not self.state.active or not self.is_current_char:
                return
            yield object()
            self._world.advance(0.06)

    def wait_action(self, duration: float = 0.0) -> bool:
        if duration > 0:
            self._world.advance(duration)
        self._world.check_flash_interrupt()
        return self.state.active and self.is_current_char

    def skill_ready(self, key: str, *, frame=None) -> bool:
        return self._world.is_skill_ready(self, key)

    def cast_skill(self, key: str) -> bool:
        return self._world.do_cast_skill(self, key, once=False).sent

    def cast_skill_once(self, key: str, *, settle: float = 0.35) -> SkillCastResult:
        return self._world.do_cast_skill(self, key, once=True, settle=settle)

    def normal_attack(self, count: int = 1, *, interval: float | None = None, down_time: float | None = None) -> bool:
        return self._world.do_normal(self, count=count, interval=interval, down_time=down_time)

    def hold_attack(self, duration: float, *, settle: float = 0.0, stop_when=None) -> bool:
        return self._world.do_hold(self, duration=duration, settle=settle)

    def dodge(self) -> bool:
        return self._world.do_simple(self, "dodge", 0.25)

    def jump(self) -> bool:
        return self._world.do_simple(self, "jump", 0.25)

    def block(self) -> bool:
        return self._world.do_simple(self, "block", 0.25)


@cache
def _sim_class(base_cls: type[BaseChar]) -> type[_SimCharMixin]:
    return type(f"Sim{base_cls.__name__}", (_SimCharMixin, base_cls), {})


def make_sim_char(combat: Combat, index: int, char_name: str, world: SimWorld) -> BaseChar:
    spec = combat.team_manager.factory.get_spec(char_name)
    base = spec.cls if spec is not None else BaseChar
    cls = _sim_class(combat.char_overrides.get(char_name, base))
    return cls(combat, index, char_name, world)
