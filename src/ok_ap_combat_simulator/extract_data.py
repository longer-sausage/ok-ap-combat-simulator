"""Extract the CN combat inputs through OK-AP's resource and version tools."""

from __future__ import annotations

import warnings
from contextlib import closing
from pathlib import Path
from typing import TYPE_CHECKING

from .build_data import CONFIGS, CombatExport, roster_from_rows
from .combat_frames import extract_frames
from .host import bind_host
from .skill_archive import FPS, SkillArchive

if TYPE_CHECKING:
    from tools.game_assets import TableArchive
    from tools.game_cdn import GameResources

_SKILL_CONFIG = "Assets/ResourcesAssets/Config/VString/AzurConfig/AzurConfig.bytes"
_BATTLE = "Assets/ResourcesAssets/Config/Battle/"


def game_resources(
    repo_root: Path | None, version: str | None, install: Path | None, cache: Path | None
) -> GameResources:
    bind_host(repo_root)
    from tools.game_cdn import CACHE, GameResources

    if install is not None and version is not None:
        raise ValueError("安装目录和显式版本不能同时指定")
    unity_version = None
    if install is not None:
        from tools.sync_game_update import detect_install_release

        _, release = detect_install_release(install, server="cn")
        version, unity_version = release.version, release.texture_version
    elif version is not None and ":" in version:
        from tools.sync_game_update import parse_version_spec

        release = parse_version_spec(version)
        version, unity_version = release.version, release.texture_version
    return GameResources("cn", version, cache or CACHE, texture_version=unity_version)


def skill_rows(archive: TableArchive) -> list[dict]:
    selected = {
        int(skill)
        for row in archive.get_table("hero_battle_info").rows
        for skill in row["skillSystem"].split("|")
        if skill
    }
    logic = {row["skillId"]: row for row in archive.get_table("skillsub_logic").rows}
    result = []
    for row in archive.get_table("skill_level").rows:
        if row["skillId"] not in selected:
            continue
        sub = logic.get(row["subSkillId"])
        if sub is None:
            raise ValueError(f"技能 {row['skillId']} 缺少子技能 {row['subSkillId']} 的逻辑配置")
        result.append(
            {
                "技能ID": row["skillId"],
                "等级": row["level"],
                "冷却原值": row["coolDown"],
                "SP消耗": row["spCost"],
                "描述参数": row["value"],
                "logic.coolDown": sub["coolDown"],
                "logic.coolDownCount": sub["coolDownCount"],
            }
        )
    missing = selected.difference(row["技能ID"] for row in result)
    if missing:
        raise ValueError(f"技能等级表缺少 {sorted(missing)}")
    return result


def _battle_configs(resources: GameResources) -> dict:
    from tools.game_assets import configure_unitypy

    unity = configure_unitypy()
    assets = resources.assets_by_prefix(_BATTLE)
    configs = {}
    for name in CONFIGS:
        path = f"{_BATTLE}{name}.asset"
        if path not in assets:
            raise ValueError(f"资源清单缺少 {path}")
        with warnings.catch_warnings():
            warnings.filterwarnings("ignore", message="No valid Unity version found.*")
            env = unity.load(resources.read_bundle(assets[path]))
            matches = [
                row
                for obj in env.objects
                if obj.type.name == "MonoBehaviour" and (row := obj.read_typetree()).get("m_Name") == name
            ]
        if len(matches) != 1:
            raise ValueError(f"预期一份 {name} 配置，找到 {len(matches)} 份")
        configs[name] = matches[0]
    return configs


def _skill_archive(resources: GameResources) -> SkillArchive:
    from tools.game_assets import MMapXorReader

    manifest = resources.manifest("raw_base_package")
    asset = next((a for a in manifest.assets if resources.strings.get(a.asset_path_vs) == _SKILL_CONFIG), None)
    if asset is None:
        raise ValueError(f"资源清单缺少 {_SKILL_CONFIG}")
    # OK-AP's file accessor checks manifest bounds, size and CRC for standalone tables.
    path = resources._table_file(manifest, asset)
    with closing(MMapXorReader(path)) as reader:
        return SkillArchive(reader.read_all_payload(), path.stat().st_size, resources.strings.get)


def extract(resources: GameResources) -> CombatExport:
    version = int(resources.version)
    try:
        archive = resources.archive
        heroes = [{"id": row["id"], "englishName": row["englishName"]} for row in archive.get_table("hero").rows]
        formulas = archive.get_table("element_formula").rows
        rows = skill_rows(archive)
        roster = roster_from_rows(heroes, rows)
        configs = _battle_configs(resources)
        attack, switch = extract_frames(_skill_archive(resources), roster, version)
        for kind, frames in (("skill", attack), ("switch", switch)):
            configs[f"{kind}_frames_{version}"] = {"version": version, "fps": FPS, "heroes": frames}
        return CombatExport(version, int(resources.texture_version), heroes, formulas, rows, configs)
    except (IndexError, KeyError) as error:
        raise ValueError(f"国服版本 {version} 的战斗资源缺少表、字段或动作引用 {error}") from error
