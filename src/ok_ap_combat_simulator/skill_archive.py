"""Read skill controls and their referenced tracks from the OK-AP AzurConfig payload."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import dataclass
from struct import Struct

_U32 = Struct("<I")
_PAIR = Struct("<II")
_REF_SIZE = 12  # object ID (uint64) and path ID (uint32)
FPS = 60


@dataclass(frozen=True, slots=True)
class Event:
    kind: str
    label: str
    start: int
    end: int


@dataclass(frozen=True, slots=True)
class Timeline:
    durations: tuple[int, ...]
    events: tuple[Event, ...]


class SkillArchive:
    """Index the v6 resource dictionary. Offsets in the payload refer to the original file."""

    def __init__(self, payload: bytes, file_size: int, string: Callable[[int], str]):
        self._data = payload
        self._base = file_size - len(payload)
        self._string = string
        self._objects: dict[bytes, int] = {}
        self._controls: dict[int, int] = {}
        self._types: dict[int, str] = {}
        if self._base < 0 or self._uint(0) != 6:
            raise ValueError("不支持的 AzurConfig 格式，需要 v6")
        self._index(self._pointer(24))
        if not self._controls:
            raise ValueError("AzurConfig 中没有技能控制表")

    def _check(self, offset: int, size: int) -> None:
        if offset < 0 or offset + size > len(self._data):
            raise ValueError(f"AzurConfig 数据越界，偏移 {offset}，长度 {size}")

    def _uint(self, offset: int) -> int:
        self._check(offset, 4)
        return _U32.unpack_from(self._data, offset)[0]

    def _pointer(self, offset: int) -> int:
        target = self._uint(offset) - self._base
        self._check(target, 4)
        return target

    def _items(self, offset: int, stride: int) -> range:
        count = self._uint(offset)
        start = offset + 4
        self._check(start, count * stride)
        return range(start, start + count * stride, stride)

    def _children(self, field: int) -> Iterator[int]:
        for item in self._items(self._pointer(field), 4):
            yield self._pointer(item)

    def _index(self, offset: int) -> None:
        # Dictionary layout: count, bucket vector, key vector, (address, type ID) vector.
        count = self._uint(offset)
        buckets = self._items(offset + 4, 4)
        keys = self._items(buckets.stop, _REF_SIZE)
        values = self._items(keys.stop, _PAIR.size)
        if count != len(keys) or count != len(values):
            raise ValueError("AzurConfig 对象索引长度不一致")
        for key, value in zip(keys, values, strict=True):
            address, type_id = _PAIR.unpack_from(self._data, value)
            if type_id not in self._types:
                qualified = self._string(type_id).partition(",")[0]
                self._types[type_id] = qualified.rsplit(".", 1)[-1].removeprefix("Config")
            kind = self._types[type_id]
            if kind == "SkillControlConfig":
                path = self._string(self._uint(key + 8))
                stem = path.rsplit("/", 1)[-1].removesuffix(".asset")
                if stem.startswith("skill_control_"):
                    self._controls[int(stem.removeprefix("skill_control_"))] = address - self._base
            else:
                self._objects[self._data[key : key + _REF_SIZE]] = value

    def _resolve(self, item: int) -> tuple[int, str]:
        ref = self._data[item : item + _REF_SIZE]
        value = self._objects.get(ref)
        if value is None:
            raise ValueError(f"AzurConfig 缺少动作轨道引用，偏移 {item}")
        address, type_id = _PAIR.unpack_from(self._data, value)
        return address - self._base, self._types[type_id]

    def _events(self, segment: int) -> Iterator[Event]:
        for item in self._items(self._pointer(segment + 8), _REF_SIZE):
            if not any(self._data[item : item + _REF_SIZE]):
                continue  # Unused track slot.
            track, kind = self._resolve(item)
            if kind != "BehaviorlineTrackControlData":
                raise ValueError(f"无法识别的技能轨道类型 {kind}")
            for clip in self._children(track + 12):
                behaviors = self._items(self._pointer(clip + 32), _REF_SIZE)
                if not behaviors or not any(self._data[behaviors.start : behaviors.start + _REF_SIZE]):
                    continue  # Placeholder clips have no behavior.
                _, behavior = self._resolve(behaviors.start)
                label = self._string(self._uint(clip + 16))
                start = self._uint(clip + 44)
                end = self._uint(clip + 48)
                if end < start:
                    raise ValueError(f"动作 {label} 的结束帧早于开始帧")
                yield Event(behavior, label, start, end)

    def timeline(self, skill_id: int) -> Timeline | None:
        """The first branch is the default cast. Alternate variants are not simultaneous hits."""
        if skill_id not in self._controls:
            return None
        header = self._pointer(self._controls[skill_id] + 8)
        if self._uint(header + 4) != skill_id or self._uint(header + 8) != FPS:
            raise ValueError(f"技能 {skill_id} 的 ID 或帧率不匹配")
        segment = next(self._children(header), None)
        if segment is None:
            return None
        durations = tuple(self._uint(item + 4) for item in self._children(segment))
        return Timeline(durations, tuple(self._events(segment)))
