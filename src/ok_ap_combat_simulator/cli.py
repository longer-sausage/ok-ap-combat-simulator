"""Command-line interface for offline combat simulations."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from dataclasses import replace
from importlib.metadata import version
from io import TextIOWrapper
from pathlib import Path
from typing import Any
from zipfile import BadZipFile

from . import build_data, golden
from .benchmark import compare_reports, run_benchmark
from .engine import SimWorld
from .fault_injection import FaultProfile, knockout_variants, run_monte_carlo
from .reporting import print_comparison, print_gantt, print_summary
from .scenarios import build_scenarios
from .scheduler_loader import LoadedScheduler, load_scheduler
from .suites import SUITE_CHOICES, build_suite
from .trace import DecisionTracer, format_trace_lines


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="ap-sim", description="OK-AP 离线战斗仿真器")
    parser.add_argument("--version", action="version", version=f"%(prog)s {version('ok-ap-combat-simulator')}")
    commands = parser.add_subparsers(dest="command", required=True)

    host = argparse.ArgumentParser(add_help=False)
    host.add_argument("--repo-root", type=Path, help="OK-AP 根目录，默认读取 AP_REPO_ROOT 或 vendor/ok-ap")
    host.add_argument(
        "--scheduler", default=os.environ.get("AP_SCHEDULER"), help="调度器模块、目录或 ZIP，可附加 :ClassName"
    )
    host.add_argument("--scheduler-class", help="显式指定调度器类名")

    replay = commands.add_parser("replay", parents=[host], help="回放动作、核对伤害或校验黄金基线")
    mode = replay.add_mutually_exclusive_group()
    mode.add_argument("--record", action="store_true", help="录制基线，默认写入 reports/golden_behavior_traces.json")
    mode.add_argument("--verify", action="store_true", help="校验基线（默认）")
    mode.add_argument("--sensitivity", action="store_true", help="比较初始印记和回能假设")
    replay.add_argument("--golden", type=Path, help="自定义基线文件，默认校验本地基线或参考摘要")
    replay.add_argument("--gantt", action="store_true", help="打印站场时间分布与轮换摘要")
    replay.add_argument("--scenario", choices=[s.name for s in build_scenarios()], metavar="NAME", help="指定单场景")
    replay.add_argument("--explain", action="store_true", help="配合 --scenario 打印决策追踪")
    replay.add_argument("--damage", action="store_true", help="打印单目标期望伤害与增益覆盖")
    replay.add_argument("--report", type=Path, help="导出逐笔伤害与覆盖 JSON")
    replay.add_argument("--profile", type=Path, help="包含 panels 和 target 的 JSON 配置")
    replay.set_defaults(handler=_replay)

    bench = commands.add_parser("bench", parents=[host], help="批量回放和 A/B 对比")
    bench.add_argument("--suite", choices=SUITE_CHOICES, default="all", help="测试套件（默认 all）")
    bench.add_argument("--real-panel", action="store_true", help="对非 matrix 用例也启用实战防御/抗性/暴击面板")
    bench.add_argument("--filter", type=str, default="", help="按套件或场景名子串过滤")
    bench.add_argument("--dps-char", type=str, default="", help="仅运行指定主 C 的场景（如 Shalle / Morwyn）")
    bench.add_argument("--max-duration", type=float, default=0.0, help="限制单场景最大仿真秒数（0 表示不限）")
    bench.add_argument("--save", type=Path, help="保存当前快照 JSON，供后续 --compare 使用")
    targets = bench.add_mutually_exclusive_group()
    targets.add_argument("--compare", type=Path, help="与历史快照 JSON 做 A/B 对比")
    targets.add_argument("--compare-target", type=str, default=None, help="与任意调度器目标做隔离 A/B 对比")
    targets.add_argument("--compare-zip", type=Path, help="与指定发布包 ZIP 做隔离 A/B 对比（带超时保护）")
    bench.add_argument("--timeout", type=float, default=30.0, help="对比子进程超时秒数（默认 30）")
    bench.add_argument("--json", type=Path, help="导出完整结构化报告 JSON")
    bench.add_argument("--top", type=int, default=12, help="最多显示多少条空转/高 cdSkip 问题")
    bench.add_argument("--show-unchanged", action="store_true", help="A/B 对比时也列出未变化用例")
    bench.add_argument("--max-empty", type=int, default=-1, help="门禁：总 empty_visits 超过该值时以非 0 退出")
    bench.add_argument(
        "--max-regression-pct", type=float, default=-1.0, help="门禁：任一用例 DPS 回退超过该百分比时以非 0 退出"
    )
    bench.add_argument("--quiet", action="store_true", help="仅写出 JSON，不打印控制台汇总")

    bench.set_defaults(handler=_bench)

    faults = commands.add_parser("faults", parents=[host], help="按随机种子注入吞键、确认延迟与视觉抖动")
    faults.add_argument("--suite", choices=SUITE_CHOICES, default="base")
    faults.add_argument("--filter", default="", help="按套件或场景名子串过滤")
    faults.add_argument("--runs", type=int, default=10, help="每个场景的仿真轮数")
    faults.add_argument("--seed", type=int, default=42)
    faults.add_argument("--swallow", type=float, default=0.08, help="技能吞键概率")
    faults.add_argument("--switch-swallow", type=float, default=0.0, help="每次切人按键被吞的概率（默认 0）")
    faults.add_argument("--knockout", action="store_true", help="依次模拟每个槽位倒地后恢复，每个槽位独立运行")
    faults.add_argument("--delayed-cd", type=float, default=0.15, help="技能确认延迟概率")
    faults.add_argument("--jitter", type=float, default=0.05, help="视觉快照丢失概率")
    faults.set_defaults(handler=_faults)

    sync = commands.add_parser(
        "sync-data",
        help="通过 OK-AP 提取国服战斗数据并生成回放基线，无需本地解包文件",
        description="同步国服战斗数据，默认写入 reports/。首次运行会按需下载 OK-AP 资源。",
    )
    sync.add_argument("--repo-root", type=Path, help="OK-AP 根目录，默认读取 AP_REPO_ROOT 或 vendor/ok-ap")
    source = sync.add_mutually_exclusive_group()
    source.add_argument(
        "--version", metavar="TABLE[:UNITY]", help="指定主表和 Unity 版本，默认使用 OK-AP 的国服锁定版本"
    )
    source.add_argument("--install", type=Path, help="从国服安装目录识别资源版本")
    sync.add_argument("--cache", type=Path, help="CDN 资源缓存根目录，默认复用 OK-AP 的 cache/game_cdn")
    dest = sync.add_mutually_exclusive_group()
    dest.add_argument("--output-dir", type=Path, help="输出两个候选 JSON 的目录，默认 reports/")
    dest.add_argument("--write", action="store_true", help="将战斗数据及基线写入本地缓存并启用该版本")
    dest.add_argument("--check", action="store_true", help="重新提取并校验已有缓存与回放基线，不覆盖结果")
    sync.add_argument("--refresh", action="store_true", help="跳过已有战斗数据，重新从 OK-AP 资源提取")
    sync.add_argument("--raw-dir", type=Path, help="可选，另存 build-data 的六份输入到空目录")

    data = commands.add_parser(
        "build-data",
        help="使用本地解包文件重建或核对技能表",
        description="离线转换本地战斗数据。没有导出文件时请使用 sync-data 自动提取。",
    )
    data.add_argument("archive", type=Path, metavar="archive.zip", help="主表 ZIP")
    data.add_argument("configs", type=Path, metavar="configs_dir", help="Unity 配置目录")
    output = data.add_mutually_exclusive_group()
    output.add_argument(
        "--output",
        type=Path,
        default=Path("reports/replay_data.json"),
        help="候选技能表，默认写入 reports/replay_data.json",
    )
    output.add_argument("--check", action="store_true", help="与当前运行数据逐项比较")
    return parser


def _build_data(args: argparse.Namespace) -> int:
    generated = build_data.build(args.archive, args.configs)
    if args.check:
        from .game_data import runtime_data

        expected = runtime_data()
        changed = sorted(key for key in generated.keys() | expected.keys() if generated.get(key) != expected.get(key))
        if changed:
            print(f"本地重建结果与运行数据不同，差异字段为 {', '.join(changed)}", file=sys.stderr)
            return 1
        print(f"重建结果与运行数据一致，共 {len(generated['skills'])} 个角色。")
        return 0
    _write_json(args.output, generated)
    print(f"已生成 {args.output}")
    return 0


def _write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")


def _replay(args: argparse.Namespace, scheduler: LoadedScheduler) -> int:
    damage = args.damage or args.report or args.profile
    if args.explain and not args.scenario:
        raise ValueError("--explain 需要搭配 --scenario 使用")
    if (args.record or args.verify) and (args.scenario or damage):
        raise ValueError("黄金基线需要完整的默认场景和面板，请单独运行 --record 或 --verify")
    if args.sensitivity and damage:
        raise ValueError("--sensitivity 不能与伤害报告同时使用")
    specs = [s for s in build_scenarios() if not args.scenario or s.name == args.scenario]
    if damage:
        profile = json.loads(args.profile.read_text(encoding="utf-8-sig")) if args.profile else {}
        if (
            not isinstance(profile, dict)
            or set(profile) - {"panels", "target"}
            or not all(isinstance(value, dict) for value in profile.values())
        ):
            raise ValueError("配置仅支持 panels 和 target，字段值必须为 JSON 对象")
        reports = {}
        for spec in specs:
            result = SimWorld(replace(spec, **profile), scheduler=scheduler).run()
            d = result["damage"]
            reports[spec.name] = d
            print(f"{spec.name} 估算 {d['total']:.1f}  每秒 {d['dps']:.1f}  破防期 {d['broken_damage']:.1f}")
            for key, row in d["coverage"].items():
                print(f"  {key} {row['seconds']:.2f}s ({row['uptime']:.1%}) 覆盖 {row['events']} 笔")
            print("  未计入", d["excluded"])
        if args.report:
            _write_json(args.report, reports)
        return 0
    if args.sensitivity:
        for spec in specs:
            print(spec.name)
            for rate in (0.5, 1.0, 1.5):
                for seeded in (True, False):
                    variant = replace(
                        spec,
                        energy_per_second=spec.energy_per_second * rate,
                        energy_per_hit=spec.energy_per_hit * rate,
                        initial_marks=spec.initial_marks if seeded else {},
                    )
                    result = SimWorld(variant, scheduler=scheduler).run()["summary"]
                    core = spec.team[0]
                    casts = result["skill_casts"].get(core, {})
                    print(
                        f"  {rate}x seeded={seeded} {core}={casts} empty={result['empty_visits']} {result['resources']}"
                    )
        return 0

    if args.scenario:
        world = SimWorld(specs[0], scheduler=scheduler)
        tracer = DecisionTracer(max_entries=None, get_time=lambda: world.now) if args.explain else None
        if tracer is not None and hasattr(world.scheduler, "trace_sink"):
            world.scheduler.trace_sink = tracer
        res = world.run()
        print_gantt(res)
        print("\n完整动作时间轴:")
        for line in format_trace_lines(res["trace"]):
            print(" ", line)
        if tracer is not None:
            print(f"\n决策追踪归因（共 {len(tracer.entries)} 条）:")
            for line in tracer.format_lines(limit=0):
                print(" ", line)
        return 0

    data = golden.run_all_scenarios(scheduler)
    if args.gantt:
        for result in data["scenarios"].values():
            print_gantt(result)
    if args.record:
        output = args.golden or Path("reports/golden_behavior_traces.json")
        _write_json(output, data)
        print(f"已录制 {len(specs)} 个场景的黄金基线到 {output}")
        return 0
    mismatches = golden.compare_golden(data, args.golden)
    if mismatches:
        print("黄金行为回归校验失败", *mismatches, sep="\n")
        return 1
    print(f"黄金行为回归校验通过，全部 {len(specs)} 个场景行为与基线一致。")
    return 0


def _run_target_in_subprocess(
    target_spec: str,
    args: argparse.Namespace,
    timeout_sec: float,
) -> dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix="ap_sim_sub_") as td:
        out_json = Path(td) / "target_report.json"
        cmd = [
            sys.executable,
            "-X",
            "utf8",
            "-m",
            "ok_ap_combat_simulator",
            "bench",
            "--suite",
            args.suite,
            "--json",
            str(out_json),
            "--quiet",
            "--scheduler",
            target_spec,
        ]
        if args.repo_root:
            cmd.extend(["--repo-root", str(args.repo_root)])
        if args.real_panel:
            cmd.append("--real-panel")
        if args.filter:
            cmd.extend(["--filter", args.filter])
        if args.dps_char:
            cmd.extend(["--dps-char", args.dps_char])
        if args.max_duration > 0:
            cmd.extend(["--max-duration", str(args.max_duration)])
        proc = subprocess.run(cmd, timeout=timeout_sec, capture_output=True, text=True, encoding="utf8")
        if proc.returncode != 0:
            msg = (proc.stderr or proc.stdout).strip()
            raise RuntimeError(f"加载对比目标失败 ({target_spec}, exit={proc.returncode}): {msg}")
        return json.loads(out_json.read_text(encoding="utf8"))


def _bench(args: argparse.Namespace, scheduler: LoadedScheduler) -> int:
    cases = build_suite(
        args.suite,
        real_panel=args.real_panel,
        name_filter=args.filter,
        dps_char=args.dps_char,
        max_duration=args.max_duration,
    )
    if not cases:
        raise ValueError("过滤条件未匹配到任何场景")

    report = run_benchmark(cases, scheduler=scheduler)
    if args.save:
        _write_json(args.save, report)
    if args.json:
        _write_json(args.json, report)
    if not args.quiet:
        print_summary(report, top_n=args.top)
    elif report["errors"]:
        for key, error in report["errors"].items():
            print(f"{key}: {error}", file=sys.stderr)

    exit_code = int(bool(report["errors"]))
    diff = None
    if args.compare or args.compare_target or args.compare_zip:
        if args.compare:
            baseline = json.loads(args.compare.read_text(encoding="utf-8-sig"))
        else:
            target = args.compare_target or str(args.compare_zip)
            baseline = _run_target_in_subprocess(target, args, args.timeout)
        diff = compare_reports(baseline, report)
        if not args.quiet:
            print_comparison(diff, show_unchanged=args.show_unchanged)
        if not diff["common_count"]:
            raise ValueError("两份报告没有可对比的共同场景")
    if args.max_empty >= 0 and report["totals"]["empty_visits"] > args.max_empty:
        print(
            f"[门禁失败] empty_visits={report['totals']['empty_visits']} > max_empty={args.max_empty}",
            file=sys.stderr,
        )
        exit_code = 1
    if diff is not None and args.max_regression_pct >= 0:
        worst = sorted((r for r in diff["rows"] if r["dps_pct"] < -args.max_regression_pct), key=lambda r: r["dps_pct"])
        if worst:
            print(
                f"[门禁失败] {len(worst)} 个用例 DPS 回退超过 {args.max_regression_pct:.2f}% "
                f"(最差: {worst[0]['key']} {worst[0]['dps_pct']:+.2f}%)",
                file=sys.stderr,
            )
            exit_code = 1
    return exit_code


def _faults(args: argparse.Namespace, scheduler: LoadedScheduler) -> int:
    cases = build_suite(args.suite, name_filter=args.filter)
    if args.knockout:
        cases = [(tag, variant) for tag, spec in cases for variant in knockout_variants(spec)]
    if not cases:
        raise ValueError("过滤条件未匹配到任何场景")
    profile = FaultProfile(
        seed=args.seed,
        swallow_prob=args.swallow,
        switch_swallow_prob=args.switch_swallow,
        delayed_cd_prob=args.delayed_cd,
        jitter_vision_prob=args.jitter,
    )
    failed = 0
    for _, spec in cases:
        report = run_monte_carlo(spec, profile, runs=args.runs, scheduler=scheduler)
        d = report["dps"]
        print(
            f"{spec.name:<44} | ok={report['ok_runs']}/{report['runs']} | "
            f"mean={d['mean']:7.1f} p10={d['p10']:7.1f} p90={d['p90']:7.1f} | "
            f"ev={report['avg_empty_visits']:4.2f} | faults={report['fault_stats']} | "
            f"vio={len(report['violations'])} err={len(report['errors'])}"
        )
        if report["errors"] or report["violations"]:
            if report["errors"]:
                print(f"  {report['errors'][0]}")
            failed += 1
    return 1 if failed else 0


def main(argv: list[str] | None = None) -> int:
    # Redirected Windows streams otherwise use the system code page even in a UTF-8 shell.
    if argv is None and sys.platform == "win32" and not os.environ.get("PYTHONIOENCODING"):
        for stream in (sys.stdout, sys.stderr):
            if isinstance(stream, TextIOWrapper) and not stream.isatty():
                stream.reconfigure(encoding="utf-8")
    parser = _parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "build-data":
            return _build_data(args)
        if args.command == "sync-data":
            from .sync_data import sync

            return sync(
                repo_root=args.repo_root,
                version=args.version,
                install=args.install,
                cache=args.cache,
                check=args.check,
                write=args.write,
                output_dir=args.output_dir,
                raw_dir=args.raw_dir,
                refresh=args.refresh,
            )
        with load_scheduler(args.scheduler, repo_root=args.repo_root, scheduler_class=args.scheduler_class) as loaded:
            return args.handler(args, loaded)
    except (OSError, ValueError, TypeError, ImportError, RuntimeError, BadZipFile, subprocess.TimeoutExpired) as error:
        parser.error(str(error))
