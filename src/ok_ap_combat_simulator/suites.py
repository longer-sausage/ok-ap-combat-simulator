"""Build standard scenarios, stress variants and team matrices for benchmark and fault runs."""

from __future__ import annotations

import itertools
from dataclasses import replace

from .scenarios import ScenarioSpec, ScriptedEvent, build_scenarios, with_realistic_combat, with_realistic_switch

REAL_TARGET: dict[str, float] = {
    "defense_ratio": 1.0,
    "resistance": 0.1,
    "broken_multiplier": 1.0,
}
ALL_INITIAL_MARKS: dict[str, int] = {
    "dark": 2,
    "water": 2,
    "light": 2,
    "earth": 2,
    "fire": 2,
    "wind": 2,
    "lightning": 2,
}
MATRIX_ROSTER: tuple[tuple[str, tuple[str, ...], tuple[str, ...]], ...] = (
    ("MinamotoChiyo", ("Cathbelle", "Abby"), ("LanXiangzi", "Luruka", "Starborn")),
    ("Shalle", ("Abby", "Luruka", "Cathbelle"), ("Luruka", "Starborn", "LanXiangzi", "Metsa")),
    ("Peipei", ("Luruka", "Abby", "Faridah"), ("Abby", "Starborn", "LanXiangzi", "Metsa")),
    ("Ruby", ("Faridah", "Abby", "Mitty"), ("Luruka", "Starborn", "LanXiangzi")),
    ("TushanXiaoyu", ("Maple", "Luruka", "Abby"), ("Metsa", "Starborn", "LanXiangzi")),
    ("Morwyn", ("Mitty", "Abby", "Luruka"), ("Starborn", "LanXiangzi", "Metsa")),
)

SUITE_CHOICES = ("base", "long", "stress", "break", "matrix", "all")


def real_panels_for(team: tuple[str, ...]) -> dict[str, dict[str, float | int]]:
    return {name: {"atk": 1000.0, "crit": 0.5, "crit_bonus": 1.0, "level": 10} for name in team}


def _dual_break_60s() -> tuple[ScriptedEvent, ...]:
    return (
        ScriptedEvent(10.0, "boss_broken"),
        ScriptedEvent(22.0, "boss_recover"),
        ScriptedEvent(40.0, "boss_broken"),
        ScriptedEvent(52.0, "boss_recover"),
    )


def _triple_break_90s() -> tuple[ScriptedEvent, ...]:
    return _dual_break_60s() + (
        ScriptedEvent(70.0, "boss_broken"),
        ScriptedEvent(82.0, "boss_recover"),
    )


def _flash_timeline_60s() -> tuple[ScriptedEvent, ...]:
    return (
        ScriptedEvent(7.0, "flash_yellow", {"preempt": True}),
        ScriptedEvent(10.0, "boss_broken"),
        ScriptedEvent(14.0, "flash_red", {"preempt": True}),
        ScriptedEvent(21.0, "flash_yellow", {"preempt": True}),
        ScriptedEvent(22.0, "boss_recover"),
        ScriptedEvent(28.0, "flash_red", {"preempt": True}),
        ScriptedEvent(35.0, "flash_yellow", {"preempt": True}),
        ScriptedEvent(40.0, "boss_broken"),
        ScriptedEvent(42.0, "flash_red", {"preempt": True}),
        ScriptedEvent(49.0, "flash_yellow", {"preempt": True}),
        ScriptedEvent(52.0, "boss_recover"),
    )


def build_suite(
    suite: str,
    *,
    real_panel: bool = False,
    name_filter: str = "",
    dps_char: str = "",
    max_duration: float = 0.0,
) -> list[tuple[str, ScenarioSpec]]:
    """构建指定测试套件的 (suite_tag, ScenarioSpec) 列表。"""
    if suite not in SUITE_CHOICES:
        raise ValueError(f"未知套件: {suite!r}（可选: {', '.join(SUITE_CHOICES)}）")

    selected = ("base", "long", "stress", "break", "matrix") if suite == "all" else (suite,)
    base_specs = build_scenarios()
    team_specs = base_specs[:8]
    cases: list[tuple[str, ScenarioSpec]] = []

    if "base" in selected:
        for spec in base_specs:
            cases.append(("base", spec))

    if "long" in selected:
        tl60 = _dual_break_60s()
        tl90 = _triple_break_90s()
        for spec in team_specs:
            cases.append(
                ("long60", replace(spec, name=f"{spec.name}__60s", duration=60.0, max_steps=1600, timeline=tl60))
            )
            cases.append(
                ("long90", replace(spec, name=f"{spec.name}__90s", duration=90.0, max_steps=2400, timeline=tl90))
            )

    if "stress" in selected:
        flash_tl = _flash_timeline_60s()
        for spec in team_specs:
            cases.append(("stress", replace(spec, name=f"{spec.name}__no_mark", initial_marks={})))
            cases.append(
                ("stress", replace(spec, name=f"{spec.name}__0e", initial_energy=dict.fromkeys(spec.team, 0.0)))
            )
            cases.append(("stress", replace(spec, name=f"{spec.name}__sw1.5", switch_cd=1.5)))
            cases.append(
                (
                    "stress",
                    replace(
                        with_realistic_switch(spec, mode="swallow", use_entry_cancel=False),
                        name=f"{spec.name}__stiff",
                    ),
                )
            )
            cases.append(
                (
                    "stress",
                    replace(
                        with_realistic_switch(spec, mode="pre_input", use_entry_cancel=True),
                        name=f"{spec.name}__entry_cancel",
                    ),
                )
            )
            cases.append(
                (
                    "stress",
                    replace(
                        with_realistic_combat(spec, mode="pre_input", use_entry_cancel=True, dynamic_break=True),
                        name=f"{spec.name}__realistic",
                    ),
                )
            )
            cases.append(
                (
                    "stress",
                    replace(spec, name=f"{spec.name}__flash60", duration=60.0, max_steps=1600, timeline=flash_tl),
                )
            )

    if "break" in selected:
        for spec in team_specs:
            for bt in (None, 3.0, 6.0, 9.0, 12.0, 15.0, 20.0):
                tag = "none" if bt is None else f"{int(bt)}s"
                tl = () if bt is None else (ScriptedEvent(bt, "boss_broken"), ScriptedEvent(bt + 12.0, "boss_recover"))
                cases.append(
                    (
                        "break",
                        replace(spec, name=f"{spec.name}__brk_{tag}", duration=45.0, max_steps=1200, timeline=tl),
                    )
                )

    if "matrix" in selected:
        tl60 = _dual_break_60s()
        seen: set[tuple[str, tuple[str, ...]]] = set()
        for core, pool1, pool2 in MATRIX_ROSTER:
            for s1, s2 in itertools.product(pool1, pool2):
                if len({core, s1, s2}) < 3:
                    continue
                key = (core, tuple(sorted((s1, s2))))
                if key in seen:
                    continue
                seen.add(key)
                team = (core, s1, s2)
                cases.append(
                    (
                        "matrix",
                        ScenarioSpec(
                            name="+".join(team),
                            description="",
                            team=team,
                            duration=60.0,
                            max_steps=1600,
                            initial_marks=dict(ALL_INITIAL_MARKS),
                            timeline=tl60,
                            panels=real_panels_for(team),
                            target=dict(REAL_TARGET),
                        ),
                    )
                )

    if real_panel:
        cases = [
            (
                tag,
                spec if tag == "matrix" else replace(spec, panels=real_panels_for(spec.team), target=dict(REAL_TARGET)),
            )
            for tag, spec in cases
        ]
    if max_duration > 0:
        cases = [(tag, replace(spec, duration=min(spec.duration, max_duration))) for tag, spec in cases]
    if name_filter:
        needle = name_filter.casefold()
        cases = [(tag, spec) for tag, spec in cases if needle in spec.name.casefold() or needle in tag.casefold()]
    if dps_char:
        target_char = dps_char.casefold()
        cases = [(tag, spec) for tag, spec in cases if spec.team[0].casefold() == target_char]
    return cases
