"""Benchmark scenarios and compare machine-readable reports without command-line I/O."""

from __future__ import annotations

import time
from collections import Counter
from typing import Any

from .engine import SimWorld
from .scenarios import ScenarioSpec
from .scheduler_loader import LoadedScheduler, load_scheduler
from .trace import extract_empty_visits


def summarize_result(tag: str, spec: ScenarioSpec, res: dict[str, Any]) -> dict[str, Any]:
    s = res["summary"]
    d = res["damage"]
    trace = res["trace"]
    cd_skip_counter = Counter(
        f"{e['char']}.{e.get('detail', {}).get('key', '')}" for e in trace if e["kind"] == "skill_cd_skip"
    )
    total = float(d["total"])
    broken_dmg = float(d.get("broken_damage", 0.0))
    empty_details = extract_empty_visits(trace)
    coverage = {
        k: {
            "seconds": round(float(v["seconds"]), 2),
            "uptime": round(float(v["uptime"]), 4),
            "events": int(v["events"]),
            "share": round(v["damage_share"], 4) if v["damage_share"] is not None else None,
        }
        for k, v in sorted(d.get("coverage", {}).items())
    }
    return {
        "suite": tag,
        "name": spec.name,
        "team": list(spec.team),
        "axis": res["axis"],
        "duration": round(float(s["duration"]), 2),
        "dps": round(float(d["dps"]), 2),
        "total": round(total, 2),
        "broken_damage": round(broken_dmg, 2),
        "broken_share": round(broken_dmg / total, 4) if total > 0 else 0.0,
        "switches": int(s["switches"]),
        "empty_visits": int(s["empty_visits"]),
        "empty_details": empty_details,
        "idle_steps": int(s["idle_steps"]),
        "steps": int(s["steps"]),
        "cd_skips": sum(cd_skip_counter.values()),
        "cd_skip_detail": dict(sorted(cd_skip_counter.items())),
        "stiff_swallows": sum(1 for e in trace if e["kind"] == "switch_stiff_swallow"),
        "skill_casts": s["skill_casts"],
        "resources": s["resources"],
        "by_char": {k: round(float(v), 2) for k, v in sorted(d.get("by_char", {}).items())},
        "coverage": coverage,
        "digest": s["digest"],
    }


def run_benchmark(cases: list[tuple[str, ScenarioSpec]], *, scheduler: LoadedScheduler | None = None) -> dict[str, Any]:
    loaded = scheduler or load_scheduler()
    t0 = time.perf_counter()
    results: dict[str, dict[str, Any]] = {}
    errors: dict[str, str] = {}
    for tag, spec in cases:
        key = f"{tag}:{spec.name}"
        try:
            res = SimWorld(spec, scheduler=loaded).run()
            results[key] = summarize_result(tag, spec, res)
        except Exception as exc:
            errors[key] = f"{type(exc).__name__}: {exc}"
    elapsed = round(time.perf_counter() - t0, 3)
    return {
        "schema": 1,
        "source": loaded.label,
        "elapsed_sec": elapsed,
        "count": len(results),
        "errors": errors,
        "totals": _aggregate(results),
        "results": results,
    }


def _aggregate(results: dict[str, dict[str, Any]]) -> dict[str, Any]:
    by_suite: dict[str, dict[str, float | int]] = {}
    for row in results.values():
        bucket = by_suite.setdefault(
            row["suite"],
            {"count": 0, "sum_dps": 0.0, "empty_visits": 0, "idle_steps": 0, "cd_skips": 0, "switches": 0},
        )
        bucket["count"] += 1
        bucket["sum_dps"] = round(float(bucket["sum_dps"]) + float(row["dps"]), 2)
        bucket["empty_visits"] += int(row["empty_visits"])
        bucket["idle_steps"] += int(row["idle_steps"])
        bucket["cd_skips"] += int(row["cd_skips"])
        bucket["switches"] += int(row["switches"])
    return {
        "sum_dps": round(sum(float(r["dps"]) for r in results.values()), 2),
        "empty_visits": sum(int(r["empty_visits"]) for r in results.values()),
        "idle_steps": sum(int(r["idle_steps"]) for r in results.values()),
        "cd_skips": sum(int(r["cd_skips"]) for r in results.values()),
        "switches": sum(int(r["switches"]) for r in results.values()),
        "by_suite": by_suite,
    }


def compare_reports(base: dict[str, Any], curr: dict[str, Any]) -> dict[str, Any]:
    """计算两份基准快照之间的逐场景与汇总差异。"""
    base_res = base.get("results", {})
    curr_res = curr.get("results", {})
    common = [k for k in curr_res if k in base_res]
    rows: list[dict[str, Any]] = []
    for k in common:
        a, b = base_res[k], curr_res[k]
        da, db = float(a["dps"]), float(b["dps"])
        pct = (db - da) / da * 100.0 if da > 0 else 0.0
        rows.append(
            {
                "key": k,
                "suite": b["suite"],
                "name": b["name"],
                "base_dps": da,
                "curr_dps": db,
                "dps_delta": round(db - da, 2),
                "dps_pct": round(pct, 2),
                "sw_delta": int(b["switches"]) - int(a["switches"]),
                "empty_delta": int(b["empty_visits"]) - int(a["empty_visits"]),
                "idle_delta": int(b["idle_steps"]) - int(a["idle_steps"]),
                "cd_skip_delta": int(b["cd_skips"]) - int(a["cd_skips"]),
                "changed": a.get("digest") != b.get("digest") or abs(db - da) > 0.01,
                "base_res": a.get("resources", {}),
                "curr_res": b.get("resources", {}),
            }
        )
    sum_base = sum(r["base_dps"] for r in rows)
    sum_curr = sum(r["curr_dps"] for r in rows)
    return {
        "base_source": base.get("source", "baseline"),
        "curr_source": curr.get("source", "current"),
        "common_count": len(rows),
        "changed_count": sum(1 for r in rows if r["changed"]),
        "base_sum_dps": round(sum_base, 2),
        "curr_sum_dps": round(sum_curr, 2),
        "sum_dps_pct": round((sum_curr - sum_base) / sum_base * 100.0, 2) if sum_base > 0 else 0.0,
        "empty_delta": sum(r["empty_delta"] for r in rows),
        "idle_delta": sum(r["idle_delta"] for r in rows),
        "cd_skip_delta": sum(r["cd_skip_delta"] for r in rows),
        "sw_delta": sum(r["sw_delta"] for r in rows),
        "rows": rows,
        "only_in_curr": sorted(k for k in curr_res if k not in base_res),
        "only_in_base": sorted(k for k in base_res if k not in curr_res),
    }
