"""Prepare, validate and explicitly activate a combat data release."""

from __future__ import annotations

import sys
from pathlib import Path

from . import golden
from .data_cache import GOLDEN, TABLE, DataCache, active_cache, cache_root, publish
from .extract_data import extract, game_resources
from .game_data import runtime_data, use_candidate, validate
from .scheduler_loader import load_scheduler


def generate(data: dict, repo_root: Path | None) -> dict[str, dict]:
    with use_candidate(validate(data)), load_scheduler(repo_root=repo_root) as scheduler:
        traces = golden.run_all_scenarios(scheduler)
    return {TABLE: data, GOLDEN: traces}


def _check(outputs: dict[str, dict], target: DataCache) -> int:
    existing = target.read(TABLE)
    if existing is None:
        print(f"未找到有效的战斗数据缓存 {target.directory}，请先运行仿真或 sync-data --write", file=sys.stderr)
        return 1
    candidate = outputs[TABLE]
    keys = sorted(key for key in existing.keys() | candidate.keys() if existing.get(key) != candidate.get(key))
    if keys:
        print(f"{TABLE} 存在差异，字段为 {', '.join(keys)}", file=sys.stderr)
    baseline = target.read(GOLDEN)
    if baseline is None:
        changes = golden.check_reference(outputs[GOLDEN], target)
    else:
        changes = golden.compare_traces(outputs[GOLDEN], baseline)
    if changes:
        print(*changes, sep="\n", file=sys.stderr)
    if keys or changes:
        return 1
    print("战斗数据缓存和回放基线校验通过")
    return 0


def sync(
    *,
    repo_root: Path | None,
    version: str | None,
    install: Path | None,
    cache: Path | None,
    check: bool,
    write: bool,
    output_dir: Path | None,
    raw_dir: Path | None,
    refresh: bool = False,
) -> int:
    if check and raw_dir is not None:
        raise ValueError("--check 不写入导出文件，不能与 --raw-dir 一起使用")
    if raw_dir is not None and raw_dir.exists() and (not raw_dir.is_dir() or any(raw_dir.iterdir())):
        raise ValueError(f"原始数据导出目录需为空，避免覆盖已有文件 {raw_dir}")

    resources = game_resources(repo_root, version, install, cache)
    if not write and version is None and install is None:
        active = active_cache()
        if (active.version, active.unity_version) != (int(resources.version), int(resources.texture_version)):
            resources = game_resources(repo_root, f"{active.version}:{active.unity_version}", None, cache)
    target = DataCache(cache_root(), int(resources.version), int(resources.texture_version))
    with target.lock():
        export = None
        data = None if refresh or check or raw_dir is not None else target.read(TABLE)
        try:
            if data is None:
                print(f"正在提取国服主表 {target.version} 和 Unity 配置 {target.unity_version}。", flush=True)
                export = extract(resources)
                data = export.replay_data()
            else:
                print(f"复用战斗数据缓存 {target.directory}")
            outputs = generate(data, repo_root)
        except (KeyError, IndexError) as error:
            raise ValueError(f"新版本数据与仿真模型不兼容，缺少字段或倍率 {error}") from error
        print(f"共 {len(data['skills'])} 个角色，完成 {len(outputs[GOLDEN]['scenarios'])} 个场景回放。")
        if check:
            return _check(outputs, target)
        if raw_dir is not None and export is not None:
            export.write(raw_dir)
            print(f"已导出 build-data 所需输入到 {raw_dir}")
        if write:
            target.store(data, outputs[GOLDEN])
            target.select(explicit=version is not None or install is not None)
            runtime_data.cache_clear()
            print(f"已更新并启用缓存 {target.directory}")
        else:
            destination = output_dir or Path("reports")
            publish(destination, outputs)
            print(f"已生成候选技能表和默认调度器基线，目录为 {destination}")
    return 0
