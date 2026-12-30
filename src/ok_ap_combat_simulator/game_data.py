"""Lazy runtime data and the manually mapped skill attributes."""

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from functools import cache

from .data_cache import active_cache
from .host import current_host

_candidate: ContextVar[dict | None] = ContextVar("candidate", default=None)


@cache
def runtime_data() -> dict:
    cache = active_cache()

    def build() -> dict:
        from .extract_data import extract

        current_host()
        from tools.game_cdn import GameResources

        resources = GameResources("cn", str(cache.version), texture_version=str(cache.unity_version))
        try:
            return validate(extract(resources).replay_data())
        except (KeyError, IndexError) as error:
            raise ValueError(f"国服版本 {cache.version} 的战斗数据不完整，缺少 {error}") from error

    return cache.load(build)


def validate(data: dict) -> dict:
    heroes = data["skills"]
    missing = {name.lower() for name in KINDS} - heroes.keys()
    if missing:
        raise ValueError(f"缺少仿真角色 {sorted(missing)}")
    for key in ("skill_frames", "switch_frames"):
        if heroes.keys() != data[key].keys() or not all(data[key].values()):
            raise ValueError(f"{key} 与角色表不匹配")
    if not data["weakness"].get("0"):
        raise ValueError("未找到默认弱点系数")
    return data


def current_data() -> dict:
    candidate = _candidate.get()
    return runtime_data() if candidate is None else candidate


def timings() -> dict:
    return current_data()["timings"]


@contextmanager
def use_candidate(data: dict) -> Iterator[None]:
    """Replay a newly generated table without modifying or loading the active cache."""
    token = _candidate.set(data)
    try:
        yield
    finally:
        _candidate.reset(token)


def switch_frame(name: str, key: str) -> dict:
    """返回指定角色入场(entry)/退场(exit)解包帧数据（60fps），缺失时返回空字典。"""
    return current_data().get("switch_frames", {}).get(name.lower(), {}).get(key, {})


def skill_frame(name: str, key: str) -> dict:
    """返回指定角色普攻(normal)/E(e)/R(r)解包帧数据（60fps），缺失时返回空字典。"""
    return current_data().get("skill_frames", {}).get(name.lower(), {}).get(key, {})


# 普攻属性、连段数、E、R、星携。双属性拆分见动作处理。
KINDS = {
    "MinamotoChiyo": ("暗", 5, "暗", "暗", "暗"),
    "Cathbelle": ("雷", 5, "雷", "雷", "雷"),
    "LanXiangzi": ("冰", 4, "冰", "暗", "冰"),
    "Abby": ("水", 4, "水", "水", "水"),
    "Luruka": ("水", 3, "水", "水", None),
    "Shalle": ("水", 6, "光", "光", "光"),
    "Peipei": ("地", 4, "地", "地", "地"),
    "Faridah": ("风", 4, "风", "风", "风"),
    "Morwyn": ("雷", 5, "雷", "雷", "雷"),
    "Mitty": ("雷", 3, "雷", "雷", "雷"),
    "Starborn": ("无", 5, "无", "无", None),
    "Ruby": ("火", 3, "火", "火", "火"),
    "Maple": ("光", 4, "光", "光", "光"),
    "Metsa": ("木", 4, "木", "木", None),
    "TushanXiaoyu": ("风", 5, "风", "风", "风"),
    "Anais": ("光", 3, "光", "光", None),
    "Symphoria": ("风", 3, "木", "风", "风"),
}
ELEMENTS = dict(
    zip(
        ["lightning", "dark", "water", "ice", "wood", "wind", "light", "earth", "fire"],
        "雷暗水冰木风光地火",
        strict=False,
    )
)


def skills(name: str) -> dict:
    return current_data()["skills"].get(name.lower(), {})
