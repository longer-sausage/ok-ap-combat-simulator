"""Decision records, input events and field-time diagnostics shared by all runners."""

from __future__ import annotations

import json
from collections import deque
from typing import Any


class DecisionTracer:
    """本地调试/回放专用的决策追踪器（挂载到 scheduler.trace_sink，不随工坊包发布）。"""

    def __init__(self, *, max_entries: int | None = 500, get_time=None) -> None:
        self._entries: deque[dict[str, Any]] = deque(maxlen=max_entries)
        self._get_time = get_time or (lambda: 0.0)

    def __call__(self, record: dict[str, Any]) -> None:
        self._entries.append({"t": round(self._get_time(), 3), **record})

    @property
    def entries(self) -> list[dict[str, Any]]:
        return list(self._entries)

    def clear(self) -> None:
        self._entries.clear()

    def format_lines(self, *, limit: int = 80) -> list[str]:
        items = list(self._entries)[-limit:] if limit > 0 else list(self._entries)
        return [
            f"{item.get('t', 0.0):6.3f}s | {item.get('kind', '?'):<16} | "
            f"{ {k: v for k, v in item.items() if k not in ('t', 'kind')} }"
            for item in items
        ]


def format_trace_lines(trace: list[dict[str, Any]]) -> list[str]:
    lines = []
    for item in trace:
        detail = json.dumps(item.get("detail", {}), ensure_ascii=False, sort_keys=True)
        lines.append(f"{item['t']:6.3f}s | {item['char']:<14} | {item['kind']:<13} | {detail}")
    return lines


ACTION_KINDS = frozenset({"skill", "skill_once", "click", "normal", "hold", "dodge", "jump", "block"})


def extract_empty_visits(trace: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """提取两次切人之间无任何有效输入的空转回合明细（含跳过的技能）。"""
    waiting = False
    start_idx = -1
    details: list[dict[str, Any]] = []
    for i, ev in enumerate(trace):
        kind = ev["kind"]
        if kind == "switch":
            if waiting and start_idx >= 0:
                start_ev = trace[start_idx]
                skips = [
                    x.get("detail", {}).get("key", "") for x in trace[start_idx + 1 : i] if x["kind"] == "skill_cd_skip"
                ]
                details.append(
                    {
                        "t": start_ev["t"],
                        "dt": round(ev["t"] - start_ev["t"], 3),
                        "char": start_ev["char"],
                        "phase": start_ev.get("detail", {}).get("phase", ""),
                        "to": ev["char"],
                        "skips": skips,
                    }
                )
            waiting = True
            start_idx = i
        elif kind in ACTION_KINDS or (kind == "world" and ev.get("detail", {}).get("event") == "external_switch"):
            # 系统换人中断当前回合，接替者也不算调度器主动切入。
            waiting = False
    return details
