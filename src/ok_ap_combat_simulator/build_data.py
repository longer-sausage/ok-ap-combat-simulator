"""Shared replay table builder and the optional, offline ZIP/JSON interchange format."""

from __future__ import annotations

import csv
import hashlib
import json
from collections.abc import Iterable
from dataclasses import dataclass
from io import StringIO, TextIOWrapper
from pathlib import Path
from typing import Any
from zipfile import ZIP_DEFLATED, ZipFile

# Only the original, unversioned exports use these defaults.
TABLE_VERSION = 36013498
UNITY_VERSION = 35950337
CONFIGS = ("ast_globalBattleConfig", "ast_elementFormulaConfig", "ast_weaknessRatioConfig")
SKILL_COLUMNS = ("技能ID", "等级", "冷却原值", "SP消耗", "描述参数", "logic.coolDown", "logic.coolDownCount")

_SKILL_KEYS = {1: "normal", 12: "e", 13: "r", 21: "entry", 22: "exit"}


def roster_from_rows(heroes: list[dict], rows: Iterable[dict]) -> dict:
    names = {row["id"]: row["englishName"].replace(" ", "").lower() for row in heroes}
    roster: dict[str, dict] = {}
    for index, row in enumerate(rows, 2):
        try:
            skill_id = int(row["技能ID"])
            hero_id, slot = divmod(skill_id, 100)
            # 星临者使用 199001，排除同名的另一套配置。
            if hero_id == 199002 or slot not in _SKILL_KEYS:
                continue
            name = names[hero_id]
            if not name:
                raise ValueError(f"角色 {hero_id} 缺少英文名")
            hero = roster.setdefault(name, {})
            key = _SKILL_KEYS[slot]
            if key not in hero:
                cooldown = row["logic.coolDown"]
                hero[key] = {
                    "id": skill_id,
                    "cd": int(row["冷却原值"] if cooldown in ("", None) else cooldown) / 1000,
                    "charges": max(1, int(row["logic.coolDownCount"] or 0)),
                    "cost": int(row["SP消耗"]),
                    "levels": {},
                }
            level = str(row["等级"])
            if hero[key]["id"] != skill_id or level in hero[key]["levels"]:
                raise ValueError(f"{name} 的技能 {skill_id} 等级 {level} 冲突")
            hero[key]["levels"][level] = [
                float(value[:-1]) if value.endswith("%") else None for value in row["描述参数"].split("|")
            ]
        except (KeyError, ValueError, TypeError, AttributeError) as error:
            raise ValueError(f"hero_skills.csv 第 {index} 行数据无效，{error}") from error
    if not roster:
        raise ValueError("没有可用的角色技能")
    return roster


def _validate_formulas(rows: list[dict], compiled: dict) -> str:
    formulas = {row["id"]: row["functionOutput"] for row in rows}
    if formulas.get(4) != "source.ATK[0]*A/10000":
        raise ValueError("主表攻击倍率公式 4 与仿真模型不符")
    if formulas.keys() != {row["id"] for row in compiled["array"]}:
        raise ValueError("Unity 公式 ID 与主表不匹配")
    return formulas[4]


def _weakness_ratios(config: dict) -> dict:
    return {
        str(row["unitId"]): {
            str(kind): ratio for kind, ratio in zip(row["collisionTypes"], row["weaknessRatios"], strict=True)
        }
        for row in [config["defaultWeaknessRatio"], *config["weaknessRatioUnits"]]
    }


def _timings(config: dict) -> dict:
    return {
        "switch_state": config["switchStateTime"] / 1000,
        "enter_dash": round(config["enterDashDuration"], 4),
        "exit_dash": round(config["exitDashDuration"], 4),
        "pre_input": config["preInputTime"] / 1000,
        "switch_witch_time": round(config["switchWitchTimeDuration"], 4),
        "switch_energy_max": int(config["maximumSwitchEnergy"]),
        "switch_energy_recover": round(config["switchEnergyRecoverTime"], 4),
        "break_boss_slow": config["breakBossSlowTime"] / 1000,
        "continuous_attack_protect": config["continuousAttackProtectTime"] / 1000,
        "share_energy_percent": round(config["shareEnergyPercent"], 4),
        "pet_share_energy_percent": round(config["petShareEnergyPercent"], 4),
    }


@dataclass
class CombatExport:
    version: int
    unity_version: int
    heroes: list[dict]
    formulas: list[dict]
    skill_rows: list[dict]
    configs: dict[str, dict]

    def replay_data(self) -> dict[str, Any]:
        def frames(kind: str) -> dict:
            name = f"{kind}_frames_{self.version}"
            if name not in self.configs:
                return {}  # Optional only for legacy, manually supplied exports.
            table = self.configs[name]
            if table.get("version", self.version) != self.version or table.get("fps", 60) != 60:
                raise ValueError(f"{name}.json 的帧数据版本或帧率与主表不匹配")
            return table["heroes"]

        battle = self.configs["ast_globalBattleConfig"]
        return {
            "version": self.version,
            "unity_version": self.unity_version,
            "skills": roster_from_rows(self.heroes, self.skill_rows),
            "weakness": _weakness_ratios(self.configs["ast_weaknessRatioConfig"]),
            "long_press": battle["longPressSkillCheckTime"] / 1000,
            "timings": _timings(battle),
            "switch_frames": frames("switch"),
            "skill_frames": frames("skill"),
            "formula4": _validate_formulas(self.formulas, self.configs["ast_elementFormulaConfig"]),
        }

    def write(self, directory: Path) -> None:
        """Write just the six inputs consumed by build-data, never a full game dump."""
        directory.mkdir(parents=True, exist_ok=True)
        if any(directory.iterdir()):
            raise ValueError(f"原始数据导出目录需为空，避免覆盖已有文件 {directory}")
        configs = directory / "configs"
        configs.mkdir()
        digests = {}
        for name, data in self.configs.items():
            content = json.dumps(data, ensure_ascii=False, allow_nan=False).encode()
            (configs / f"{name}.json").write_bytes(content)
            digests[name] = hashlib.sha256(content).hexdigest()
        manifest = {"version": self.version, "unity_version": self.unity_version, "configs": digests}
        buffer = StringIO(newline="")
        writer = csv.DictWriter(buffer, fieldnames=SKILL_COLUMNS)
        writer.writeheader()
        writer.writerows(self.skill_rows)
        with ZipFile(directory / f"combat_{self.version}.zip", "x", compression=ZIP_DEFLATED) as archive:
            archive.writestr("manifest.json", json.dumps(manifest))
            archive.writestr("tables/hero.json", json.dumps(self.heroes, ensure_ascii=False))
            archive.writestr("tables/element_formula.json", json.dumps(self.formulas))
            archive.writestr("hero_skills.csv", buffer.getvalue().encode("utf-8-sig"))


def _read_export(archive: ZipFile, configs: Path) -> CombatExport:
    manifest = json.loads(archive.read("manifest.json")) if "manifest.json" in archive.namelist() else None
    version = int(manifest["version"]) if manifest is not None else TABLE_VERSION
    unity_version = int(manifest["unity_version"]) if manifest is not None else UNITY_VERSION
    data = {}
    for name in (*CONFIGS, f"skill_frames_{version}", f"switch_frames_{version}"):
        path = configs / f"{name}.json"
        if manifest is None and name not in CONFIGS and not path.exists():
            continue
        content = path.read_bytes()
        if manifest is not None and hashlib.sha256(content).hexdigest() != manifest["configs"][name]:
            raise ValueError(f"{path} 与主表 ZIP 中的校验值不一致，请使用同一次导出的配置")
        data[name] = json.loads(content)
    with archive.open("hero_skills.csv") as raw, TextIOWrapper(raw, encoding="utf-8-sig", newline="") as stream:
        rows = csv.DictReader(stream, strict=True)
        missing = set(SKILL_COLUMNS).difference(rows.fieldnames or ())
        if missing:
            raise ValueError(f"hero_skills.csv 缺少列 {', '.join(sorted(missing))}")
        skills = list(rows)
    return CombatExport(
        version,
        unity_version,
        json.loads(archive.read("tables/hero.json")),
        json.loads(archive.read("tables/element_formula.json")),
        skills,
        data,
    )


def build(archive: Path, configs: Path) -> dict:
    """Convert a local export without loading OK-AP or contacting the CDN."""
    if not archive.is_file() or not configs.is_dir():
        missing = archive if not archive.is_file() else configs
        raise FileNotFoundError(
            f"缺少本地解包数据 {missing}。请用 build-data <archive.zip> <configs_dir> 指定输入，或运行 sync-data 自动提取。"
        )
    try:
        with ZipFile(archive) as export:
            return _read_export(export, configs).replay_data()
    except KeyError as error:
        raise ValueError(f"解包数据缺少文件或字段 {error}") from error
    except csv.Error as error:
        raise ValueError(f"hero_skills.csv 格式错误，{error}") from error
