"""Scenario descriptions, timing presets and the deterministic reference encounters."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Any


@dataclass(frozen=True)
class ScriptedEvent:
    """时间轴上预设的外部战斗环境变化。"""

    at: float
    kind: str  # boss_broken / boss_recover / marks / flash_yellow / flash_red / block_switch / external_switch / knockout / revive
    payload: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ScenarioSpec:
    """单个确定性仿真场景配置。"""

    name: str
    description: str
    team: tuple[str, ...]
    duration: float = 28.0
    max_steps: int = 600
    switch_cd: float = 1.0
    switch_duration: float = 0.10  # 切人确认耗时（真实模式可用 timings.enter_dash=0.25s）
    switch_stiffness: float = 0.0  # 切人后动作僵直窗口（>0 时启用，如 0.15s 或 switch_state=0.40s）
    switch_stiffness_mode: str = "wait"  # "wait" | "swallow" | "pre_input"
    switch_global_lock: float = 0.0  # 全局切人锁（期间禁止再次切人，如 switch_state=0.40s）
    use_entry_cancel_frames: bool = False  # 触发入场技(21)时叠加解包的分角色后摇取消起手帧
    exit_buff_delay: bool = False  # 退场技(22)增益按解包 effect_at 延迟生效
    use_skill_frames: bool = False  # E/R/普攻按解包帧数据(skill_frames)推进真实动作时长
    r_cutscene_lock: bool = False  # R 技能演出镜头期间锁定切人(cutscene_sec)
    multi_hit_frames: bool = False  # E/R 多段技能按解包命中帧(hit_secs)分段结算以精确采样 Buff
    real_energy_sharing: bool = False  # 启用解包后台能量共享比例(shareEnergyPercent=0.5 / pet=1.0)
    dynamic_boss_break: bool = False  # 启用削韧/失衡条自动触发 Boss 破防与恢复
    boss_stagger_max: float = 100.0
    boss_break_duration: float = 12.0
    initial_marks: dict[str, int] = field(default_factory=dict)
    initial_boss_broken: bool = False
    skill_cooldowns: dict[str, float] = field(default_factory=lambda: {"q": 8.0})
    initial_energy: dict[str, float] = field(default_factory=dict)
    energy_per_second: float = 3.0
    energy_per_hit: float = 2.0
    initial_ammo: int = 0
    mark_cap: int = 5
    r_disabled_chars: tuple[str, ...] = ()
    fail_skill_once: tuple[tuple[str, str, int], ...] = ()  # (char_name, key, attempt_index_1based)
    unconfirmed_skill_once: tuple[tuple[str, str, int], ...] = ()  # (char_name, key, attempt_index_1based) -> SENT
    partial_charge_returns_sent: bool = False  # 多层充能消耗 1 层但仍有剩余充能时返回 SENT
    zero_step_advance: float = 0.10  # 零耗时记账/等待拍的默认步进（保持历史基线一致）
    timeline: tuple[ScriptedEvent, ...] = ()
    panels: dict[str, dict] = field(default_factory=dict)
    target: dict = field(default_factory=dict)


def with_realistic_switch(
    spec: ScenarioSpec,
    *,
    mode: str = "pre_input",
    use_entry_cancel: bool = False,
    exit_buff_delay: bool = True,
) -> ScenarioSpec:
    """基于解包全局战斗参数构造带真实切人僵直、全局切人锁与退场 Buff 延迟的场景副本。"""
    from .game_data import timings

    enter_dash = float(timings().get("enter_dash", 0.25))
    switch_state = float(timings().get("switch_state", 0.40))
    return replace(
        spec,
        switch_duration=enter_dash,
        switch_stiffness=round(max(0.0, switch_state - enter_dash), 4),
        switch_stiffness_mode=mode,
        switch_global_lock=switch_state,
        use_entry_cancel_frames=use_entry_cancel,
        exit_buff_delay=exit_buff_delay,
    )


def with_realistic_combat(
    spec: ScenarioSpec,
    *,
    mode: str = "pre_input",
    use_entry_cancel: bool = True,
    dynamic_break: bool = False,
) -> ScenarioSpec:
    """启用全套解包战斗真实模型：切人僵直、分角色技能/取消帧、大招演出锁、多段命中帧与 0.5 后台回能。"""
    base = with_realistic_switch(spec, mode=mode, use_entry_cancel=use_entry_cancel, exit_buff_delay=True)
    return replace(
        base,
        use_skill_frames=True,
        r_cutscene_lock=True,
        multi_hit_frames=True,
        real_energy_sharing=True,
        dynamic_boss_break=dynamic_break,
    )


def build_scenarios() -> tuple[ScenarioSpec, ...]:
    """覆盖六大核心队伍、通用兜底、提前破防、闪光抢占、冷却阻塞与失败重试的标准基准场景集。"""
    return (
        ScenarioSpec(
            name="chiyo_cathbelle_lanxiangzi_normal",
            description="源千代+姬瑟贝露+兰香子：双轮暖机 → 破防爆发 → 泄业火 → 进入下一轮",
            team=("MinamotoChiyo", "Cathbelle", "LanXiangzi"),
            duration=30.0,
            initial_marks={"dark": 2},
            timeline=(
                ScriptedEvent(10.5, "boss_broken"),
                ScriptedEvent(22.0, "boss_recover"),
            ),
        ),
        ScenarioSpec(
            name="chiyo_cathbelle_luruka_early_break",
            description="源千代+姬瑟贝露+璐璐卡：暖机途中提前破防 + 黄光弹反抢占",
            team=("MinamotoChiyo", "Cathbelle", "Luruka"),
            duration=26.0,
            initial_marks={"dark": 2},
            timeline=(
                ScriptedEvent(4.2, "boss_broken"),
                ScriptedEvent(9.0, "flash_yellow", {"preempt": True}),
                ScriptedEvent(18.0, "boss_recover"),
            ),
        ),
        ScenarioSpec(
            name="chiyo_abby_luruka_incomplete_vs_break",
            description="源千代+阿比+璐璐卡：先常规破盾循环，后破防爆发",
            team=("MinamotoChiyo", "Abby", "Luruka"),
            duration=26.0,
            initial_marks={"dark": 1},
            timeline=(
                ScriptedEvent(8.5, "boss_broken"),
                ScriptedEvent(19.0, "boss_recover"),
            ),
        ),
        ScenarioSpec(
            name="tushan_maple_metsa_cycle",
            description="涂山小玉+枫+梅查：专属模式三连轮换 + 折扇结缘消耗",
            team=("TushanXiaoyu", "Maple", "Metsa"),
            duration=24.0,
            timeline=(
                ScriptedEvent(9.0, "boss_broken"),
                ScriptedEvent(17.0, "boss_recover"),
            ),
        ),
        ScenarioSpec(
            name="morwyn_mitty_starborn_quickswap",
            description="末音+米蒂+星临者：24s 小合轴完整阶段流转",
            team=("Morwyn", "Mitty", "Starborn"),
            duration=28.0,
            initial_marks={"wind": 2, "lightning": 2},
        ),
        ScenarioSpec(
            name="peipei_luruka_abby_and_onfield_break",
            description="佩佩+璐璐卡+阿比：铺场破盾 + 在场破防原地变招爆发",
            team=("Peipei", "Luruka", "Abby"),
            duration=26.0,
            initial_marks={"earth": 2, "light": 2},
            timeline=(
                ScriptedEvent(6.5, "boss_broken"),
                ScriptedEvent(16.0, "boss_recover"),
            ),
        ),
        ScenarioSpec(
            name="ruby_faridah_luruka_ammo_and_break",
            description="红宝石+法兰塔+璐璐卡：破盾队 + 弹药归零停手 + 破防大招连射",
            team=("Ruby", "Faridah", "Luruka"),
            duration=26.0,
            initial_marks={"fire": 2, "lightning": 2},
            timeline=(
                ScriptedEvent(6.0, "boss_broken"),
                ScriptedEvent(18.0, "boss_recover"),
            ),
        ),
        ScenarioSpec(
            name="shalle_abby_luruka_multiphase",
            description="夏儿+阿比+璐璐卡：多阶段轴流转 + 破防转爆发",
            team=("Shalle", "Abby", "Luruka"),
            duration=28.0,
            initial_marks={"water": 2, "light": 2},
            timeline=(
                ScriptedEvent(11.0, "boss_broken"),
                ScriptedEvent(21.0, "boss_recover"),
            ),
        ),
        ScenarioSpec(
            name="generic_roles_fallback_with_flash",
            description="无核心通用职业配队（Anais+Abby+Symphoria）+ 闪光黄光打断保留微队列",
            team=("Anais", "Abby", "Symphoria"),
            duration=20.0,
            timeline=(
                ScriptedEvent(4.5, "flash_yellow", {"preempt": True}),
                ScriptedEvent(8.0, "boss_broken"),
                ScriptedEvent(14.0, "boss_recover"),
            ),
        ),
        ScenarioSpec(
            name="switch_cd_and_retry_recovery",
            description="源千代队遇切人冷却阻塞 + 技能首次失败重试 + 交接恢复",
            team=("MinamotoChiyo", "Cathbelle", "Starborn"),
            duration=22.0,
            initial_marks={"dark": 2},
            fail_skill_once=(("MinamotoChiyo", "e", 1),),
            timeline=(
                ScriptedEvent(0.5, "block_switch", {"slot": 0, "duration": 1.2}),
                ScriptedEvent(9.5, "boss_broken"),
            ),
        ),
    )
