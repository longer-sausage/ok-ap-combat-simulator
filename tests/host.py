"""Bind the integration tests to OK-AP before importing its combat classes."""

from ok_ap_combat_simulator import load_scheduler
from ok_ap_combat_simulator.scheduler_loader import DEFAULT_SCHEDULER

VISION_KEYS = load_scheduler(DEFAULT_SCHEDULER).vision_keys

from src.char.base_char import SkillCastResult  # noqa: E402
from src.char.roles import RoleAssaultBehavior, RoleDPSBehavior  # noqa: E402
from src.combat.char_factory import CharFactory  # noqa: E402
from src.combat.combat_events import InterruptKind  # noqa: E402
from src.combat.combat_policy import CombatPolicy  # noqa: E402
from src.combat.combat_state import BossState  # noqa: E402
from src.combat.default_scheduler.actions import PerformResult, act_custom  # noqa: E402
from src.combat.default_scheduler.rules import AxisRule  # noqa: E402
from src.combat.default_scheduler.scheduler import DefaultScheduler  # noqa: E402
from src.combat.default_scheduler.tags import TAG_BOSS_BROKEN  # noqa: E402

__all__ = [
    "AxisRule",
    "BossState",
    "CharFactory",
    "CombatPolicy",
    "DefaultScheduler",
    "InterruptKind",
    "PerformResult",
    "RoleAssaultBehavior",
    "RoleDPSBehavior",
    "SkillCastResult",
    "TAG_BOSS_BROKEN",
    "act_custom",
    "VISION_KEYS",
]
