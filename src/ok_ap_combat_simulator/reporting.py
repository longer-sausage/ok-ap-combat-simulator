"""Render simulation and comparison results for the terminal."""

from typing import Any


def print_gantt(result: dict[str, Any]) -> None:
    s = result["summary"]
    total = max(s["duration"], 1e-6)
    print(f"\n--- {result['scenario']} ({result['axis']}) | {result['description']} ---")
    casts_total = sum(sum(counts.values()) for counts in s["skill_casts"].values())
    print(
        f"Duration={s['duration']:.2f}s | Steps={s['steps']} | Idle={s['idle_steps']} | "
        f"Switches={s['switches']} | Empty={s['empty_visits']} | Casts={casts_total} | Digest={s['digest']}"
    )
    print(f"Rotation: {' -> '.join(s['rotation'][:14])}{' ...' if len(s['rotation']) > 14 else ''}")
    print("Resources:", s["resources"])
    for ch, secs in s["field_time"].items():
        pct = secs / total * 100.0
        bar = "#" * round(pct / 2.5)
        casts = s["skill_casts"].get(ch, {})
        print(f"  {ch:<14} {secs:5.2f}s ({pct:5.1f}%) |{bar:<40}| skills={casts}")


def print_summary(report: dict[str, Any], *, top_n: int = 12) -> None:
    tot = report["totals"]
    print(
        f"=== 仿真汇总 [{report['source']}] | 用例={report['count']} | 异常={len(report['errors'])} "
        f"| 耗时={report['elapsed_sec']:.2f}s ==="
    )
    print(
        f"  总计: sum_dps={tot['sum_dps']:.2f} | switches={tot['switches']} | "
        f"empty_visits={tot['empty_visits']} | idle_steps={tot['idle_steps']} | cd_skips={tot['cd_skips']}"
    )
    for tag, b in tot["by_suite"].items():
        print(
            f"  - {tag:<8} count={b['count']:>2} | sum_dps={b['sum_dps']:>10.2f} | "
            f"sw={b['switches']:>3} | ev={b['empty_visits']:>3} | idle={b['idle_steps']:>4} | cdSkip={b['cd_skips']:>3}"
        )
    if report["errors"]:
        print("  [异常用例]")
        for k, msg in report["errors"].items():
            print(f"    ! {k}: {msg}")

    offenders = [r for r in report["results"].values() if r["empty_visits"] > 0 or r["cd_skips"] >= 10]
    offenders.sort(key=lambda r: (-r["empty_visits"], -r["idle_steps"], -r["cd_skips"]))
    if offenders and top_n > 0:
        print(f"\n=== 空转 / 高 CD 跳过 Top {min(top_n, len(offenders))} ===")
        for r in offenders[:top_n]:
            print(
                f"  {r['suite']:<7} {r['name']:<46} | DPS={r['dps']:8.1f} | "
                f"sw={r['switches']:2d} ev={r['empty_visits']:2d} idle={r['idle_steps']:3d} cdSkip={r['cd_skips']:2d}"
            )
            if r["empty_details"]:
                sample = r["empty_details"][0]
                print(
                    f"          例: {sample['t']:.2f}s(+{sample['dt']:.2f}s) {sample['char']}[{sample['phase']}] "
                    f"skips={sample['skips']} -> {sample['to']}"
                )


def print_comparison(diff: dict[str, Any], *, show_unchanged: bool = False) -> None:
    print(f"\n=== A/B 对比: {diff['base_source']} -> {diff['curr_source']} ===")
    print(
        f"  共同用例={diff['common_count']} (变更={diff['changed_count']}) | "
        f"sum_dps: {diff['base_sum_dps']:.2f} -> {diff['curr_sum_dps']:.2f} ({diff['sum_dps_pct']:+.2f}%)"
    )
    print(
        f"  Δswitches={diff['sw_delta']:+d} | Δempty={diff['empty_delta']:+d} | "
        f"Δidle={diff['idle_delta']:+d} | ΔcdSkip={diff['cd_skip_delta']:+d}"
    )
    rows = diff["rows"] if show_unchanged else [r for r in diff["rows"] if r["changed"]]
    rows = sorted(rows, key=lambda r: r["dps_pct"])
    if not rows:
        print("  （无行为或数值变化）")
        return
    print(f"{'case':<52} | {'base DPS':>9} | {'curr DPS':>9} | {'Δ%':>7} | {'Δev':>4} | {'Δidle':>5} | {'Δsw':>4}")
    print("-" * 106)
    for r in rows:
        print(
            f"{r['key']:<52} | {r['base_dps']:9.1f} | {r['curr_dps']:9.1f} | {r['dps_pct']:+6.2f}% | "
            f"{r['empty_delta']:+4d} | {r['idle_delta']:+5d} | {r['sw_delta']:+4d}"
        )
