"""Map default skill timelines to replay timings. All intervals are in 60 Hz frames."""

from __future__ import annotations

from .skill_archive import FPS, Event, SkillArchive, Timeline

# The original CN replay model used a selection of named tracks and a few estimated
# timings. Keep that interpretation only for the corresponding data release.
CALIBRATED_VERSION = 36013498
_HIT_TYPES = {"InjectToTargetKeyFrameBehaviorData", "InjectToTargetBehaviorV2Data", "CreateBulletBehaviorData"}


def _seconds(frames: int) -> float:
    return round(frames / FPS, 4)


def _required(archive: SkillArchive, skill_id: int) -> Timeline:
    timeline = archive.timeline(skill_id)
    if not timeline or not timeline.events or not timeline.durations:
        raise ValueError(f"技能 {skill_id} 缺少默认动作轨道")
    return timeline


def _action(timeline: Timeline, slot: str, calibrated: bool) -> int:
    durations = timeline.durations
    if not calibrated:
        return durations[0]
    # The historical model leaves the duration unknown for segmented animations
    # without an explicit duration for alternate branches.
    named = [e for e in timeline.events if e.label == "动作"]
    if slot == "exit":
        return max((e.end for e in named), default=durations[0])
    if len(named) == 1 or (slot in {"normal", "r"} and len(durations) == 1 and len(named) == 2):
        return max(e.end for e in named)
    return durations[0] if len(durations) > 1 else 0


def _cancel(timeline: Timeline, skill_id: int, calibrated: bool, fallback: int) -> int:
    bridges = [e for e in timeline.events if e.kind == "EventBridgeBehaviorData" and e.start > 1]
    if calibrated:
        # Legacy estimates for Chiyo and Shalle did not correspond to explicit bridge clips.
        if skill_id == 10400113:
            return 292
        if skill_id == 10900213:
            return 260
        # Faridah's chained transitions do not end the current attack.
        if skill_id in (11100101, 11100102, 11100103, 11100104, 11100121):
            return fallback
        bridges = [e for e in bridges if ("打断" in e.label or "桥接" in e.label) and "移动打断" not in e.label]
    return min((e.start for e in bridges), default=fallback)


def _historical_hits(skill_id: int, events: tuple[Event, ...]) -> list[int]:
    # Resolve the selected attacks by track label, not by their position in the file.
    # Decorative collisions, hit pauses and alternate-stance hits are excluded.
    if skill_id == 10101412:
        return [28, 32]  # Lanxiangzi's summon has no direct hit track on the caster.
    if skill_id in (10800501, 10800502, 10101013):
        return []
    if skill_id == 10300213:
        return sorted({e.start for e in events if any(key in e.label for key in ("攻击框6", "攻击框7", "无限子弹"))})
    hits = [
        e
        for e in events
        if e.kind in _HIT_TYPES
        and any(marker in e.label for marker in ("攻击框", "攻击碰撞", "子弹"))
        and "震屏" not in e.label
    ]
    if skill_id == 19900803:
        first = min(e.start for e in hits)
        return [e.start for e in events if "吸引到中心" in e.label and e.start >= first]
    if skill_id in (10100803, 10100804):
        return [max(e.start for e in hits if "攻击框2" in e.label)]
    if skill_id == 10800512:
        return [min(e.start for e in hits if e.label == "攻击框2")]
    labels = {
        11100113: ("攻击框1 消耗", "攻击框1 新增"),
        10800513: ("攻击框1 - hit 1",),
        10101413: ("攻击框2 hit10",),
        19900813: ("子弹-地面法阵", "攻击框-最后1hit伤害"),
        10101012: ("小技能攻击框 - 1~5段hit",),
    }
    if skill_id in labels:
        hits = [e for e in hits if e.label in labels[skill_id]]
    return sorted({e.start for e in hits})


def _hits(skill_id: int, timeline: Timeline, calibrated: bool) -> list[int]:
    if calibrated:
        return _historical_hits(skill_id, timeline.events)
    return sorted(
        {
            e.start
            for e in timeline.events
            if e.kind in _HIT_TYPES and not any(s in e.label for s in ("震屏", "顿帧", "冻结帧", "触发调谐"))
        }
    )


def _normal(archive: SkillArchive, skill_id: int, calibrated: bool) -> dict:
    steps, hits = [], []
    # Slots 01–05 are the replay combo. Some unused slots exist as empty controls.
    for current in range(skill_id, skill_id + 5):
        timeline = archive.timeline(current)
        if not timeline or not timeline.events:
            break
        if not timeline.durations:
            raise ValueError(f"普攻 {current} 缺少动作时长")
        fallback = 45 if _action(timeline, "normal", calibrated) else 15
        cancel = _cancel(timeline, current, calibrated, fallback)
        steps.append(_seconds(max(8, min(cancel, 54))))
        hits.append(min(_hits(current, timeline, calibrated), default=0))
    if not steps:
        raise ValueError(f"普攻 {skill_id} 缺少连段数据")
    return {
        "id": skill_id,
        "segments": len(steps),
        "step_secs": steps,
        "avg_step": round(sum(steps) / len(steps), 4),
        "hit_frames": hits,
    }


def _cutscene(timeline: Timeline, skill_id: int, cancel: int, calibrated: bool) -> int:
    if calibrated and skill_id == 10100713:
        return 2 * FPS  # Pengpeng's original estimated lock.
    cameras = [e for e in timeline.events if e.kind.startswith("Timeline") and e.start == 0]
    if calibrated and skill_id not in (10800313, 10100813):
        cameras = [e for e in cameras if e.label == "大招镜头"]
    return max((e.end for e in cameras), default=cancel)


def _active(timeline: Timeline, slot: str, skill_id: int, calibrated: bool) -> dict:
    action = _action(timeline, slot, calibrated)
    cancel = _cancel(timeline, skill_id, calibrated, action)
    cutscene = _cutscene(timeline, skill_id, cancel, calibrated) if slot == "r" else 0
    hits = _hits(skill_id, timeline, calibrated)
    return {
        "id": skill_id,
        "action_f": action,
        "cancel_at_f": cancel,
        "cancel_at": _seconds(cancel),
        "cutscene_f": cutscene,
        "cutscene_sec": _seconds(cutscene),
        "hit_frames": hits,
        "hit_secs": [_seconds(f) for f in hits],
    }


def _switch(timeline: Timeline, slot: str, skill_id: int, calibrated: bool) -> dict:
    action = _action(timeline, slot, calibrated)
    if slot == "entry":
        early = min((e.end for e in timeline.events if e.kind == "EventBridgeBehaviorData" and e.start == 0), default=0)
        cancel = _cancel(timeline, skill_id, calibrated, early or action)
        return {
            "id": skill_id,
            "cancel_at_f": cancel,
            "cancel_at": _seconds(cancel),
            "early_interrupt_end_f": early,
            "action_f": action,
        }
    fade = next(([e.start, e.end] for e in timeline.events if "淡出" in e.label), [])
    effect = next((e.start for e in timeline.events if "buff" in e.label.lower() or "加攻" in e.label), 0)
    return {"id": skill_id, "effect_at_f": effect, "effect_at": _seconds(effect), "fade_f": fade, "action_f": action}


def extract_frames(archive: SkillArchive, roster: dict, version: int) -> tuple[dict, dict]:
    calibrated = version == CALIBRATED_VERSION
    attacks, switches = {}, {}
    for hero, skills in sorted(roster.items()):
        if not {"normal", "e", "r"} <= skills.keys() or not {"entry", "exit"} & skills.keys():
            raise ValueError(f"{hero} 缺少普攻、E、R 或切人技")
        attacks[hero] = {"normal": _normal(archive, skills["normal"]["id"], calibrated)}
        switches[hero] = {}
        for slot in ("e", "r", "entry", "exit"):
            if slot not in skills:
                continue
            skill_id = skills[slot]["id"]
            timeline = _required(archive, skill_id)
            if slot in ("entry", "exit"):
                switches[hero][slot] = _switch(timeline, slot, skill_id, calibrated)
            else:
                attacks[hero][slot] = _active(timeline, slot, skill_id, calibrated)
    return attacks, switches
