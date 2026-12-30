"""Reference traces for the default scheduler at the pinned OK-AP revision."""

from __future__ import annotations

import difflib
import hashlib
import json
from pathlib import Path
from typing import Any

from .data_cache import GOLDEN, TABLE, DataCache, cache_root
from .engine import SimWorld
from .game_data import current_data
from .scenarios import build_scenarios
from .scheduler_loader import LoadedScheduler, load_scheduler
from .trace import format_trace_lines

TRACE_SCHEMA_VERSION = 4


def run_all_scenarios(scheduler: LoadedScheduler | None = None) -> dict[str, Any]:
    loaded = scheduler or load_scheduler()
    results = {}
    for spec in build_scenarios():
        result = SimWorld(spec, scheduler=loaded).run()
        damage = result.pop("damage")
        result["summary"]["damage_digest"] = hashlib.sha256(json.dumps(damage, sort_keys=True).encode()).hexdigest()[
            :16
        ]
        results[spec.name] = result
    return {
        "schema_version": TRACE_SCHEMA_VERSION,
        "scenarios": results,
    }


# Independently recorded by the pre-refactor default scheduler (OK-AP 1fe88438).
# These are checksums of behavior, never game tables or replay fixtures.
_REFERENCE_RELEASE = (36013498, 35950337)
_REFERENCE = {
    "chiyo_cathbelle_lanxiangzi_normal": "5e133a40e3fc1b156d1a9c67c62d09b3d3d723bf3560d932c40b410c16ad9d71",
    "chiyo_cathbelle_luruka_early_break": "4071f5b6ee50a5c992a52dacc3d3139c1c7c8ee3eab24e8883deaadfe5c2065c",
    "chiyo_abby_luruka_incomplete_vs_break": "b6960250be2e96b04e33ea48960f041d14bbb554eae5759b9761782e0ae922e4",
    "tushan_maple_metsa_cycle": "12f374839a484a7f7f5ba61518332b6975649b2dbc94988dfab8f65b6c8d8a1f",
    "morwyn_mitty_starborn_quickswap": "3e1d6203754c7c2566bed2a555784dbdafabe42db9d24870984788cdfe661944",
    "peipei_luruka_abby_and_onfield_break": "a19d08dda1cce57edd91b62cf59de1003d2116e35cfddf5b19858c9b79e567f6",
    "ruby_faridah_luruka_ammo_and_break": "cf355a8370374e60a2e98f4c0ab4b4551276c00586c5da70d1688db058b25da4",
    "shalle_abby_luruka_multiphase": "ae5331bf1f105f7e722eee82ac6af6246676baee78992adf5072efe2a302ba3d",
    "generic_roles_fallback_with_flash": "46ed14e2b4f469ed507479f5aca406e72be229a3bd3e9c9bd8840f9646b2d750",
    "switch_cd_and_retry_recovery": "1f1087f0dd6c0f9550a634a42db82f1c3620a6a6a7b4eef79c7439b82bc71039",
}


def _signature(result: dict) -> str:
    content = json.dumps([result["trace"], result["summary"]], sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(content.encode()).hexdigest()


def check_reference(actual: dict, cache: DataCache) -> list[str]:
    """A first run must pass independent expectations before it can populate the trace cache."""
    if (cache.version, cache.unity_version) != _REFERENCE_RELEASE:
        return ["此版本尚无已确认的基线，请使用 sync-data --version 主表版本:Unity版本 --write 或 --golden 指定基线"]
    if actual.get("schema_version") != TRACE_SCHEMA_VERSION:
        return ["[格式偏移] 黄金基线版本与当前仿真器不一致"]
    scenarios = actual["scenarios"]
    return [
        f"[行为偏移] {name} 与参考摘要不一致"
        for name in sorted(_REFERENCE.keys() | scenarios.keys())
        if name not in scenarios or _signature(scenarios[name]) != _REFERENCE.get(name)
    ]


def verify_golden(path: Path | None = None, *, scheduler: LoadedScheduler | None = None) -> list[str]:
    return compare_golden(run_all_scenarios(scheduler), path)


def compare_golden(actual: dict[str, Any], path: Path | None = None) -> list[str]:
    if path is not None:
        if not path.is_file():
            return [f"黄金基线文件不存在: {path}（请先运行 --record）"]
        return compare_traces(actual, json.loads(path.read_text(encoding="utf-8")))

    data = current_data()
    cache = DataCache(cache_root(), data["version"], data["unity_version"])
    expected = cache.read(GOLDEN)
    if expected is None:
        mismatches = check_reference(actual, cache)
        if mismatches:
            return mismatches
        with cache.lock():
            expected = cache.read(GOLDEN)
            if expected is None:
                if cache.read(TABLE) == data:
                    cache.store(data, actual)
                return []
    return compare_traces(actual, expected)


def compare_traces(actual: dict, expected: dict) -> list[str]:
    mismatches: list[str] = []
    if expected.get("schema_version") != TRACE_SCHEMA_VERSION:
        mismatches.append("[格式偏移] 黄金基线版本与当前仿真器不一致")

    exp_scenarios = expected.get("scenarios", {})
    act_scenarios = actual.get("scenarios", {})

    for name in sorted(set(exp_scenarios) | set(act_scenarios)):
        if name not in exp_scenarios:
            mismatches.append(f"[新增场景未入基线] {name}")
            continue
        if name not in act_scenarios:
            mismatches.append(f"[场景缺失] {name}")
            continue
        exp_trace = exp_scenarios[name]["trace"]
        act_trace = act_scenarios[name]["trace"]
        if exp_trace != act_trace:
            diff = list(
                difflib.unified_diff(
                    format_trace_lines(exp_trace),
                    format_trace_lines(act_trace),
                    fromfile=f"golden/{name}",
                    tofile=f"current/{name}",
                    lineterm="",
                    n=2,
                )
            )
            preview = "\n".join(diff[:40])
            if len(diff) > 40:
                preview += f"\n... (共 {len(diff)} 行 diff，已截断)"
            mismatches.append(f"[行为偏移] {name}:\n{preview}")
        elif exp_scenarios[name]["summary"] != act_scenarios[name]["summary"]:
            mismatches.append(f"[指标偏移] {name}")
    return mismatches
