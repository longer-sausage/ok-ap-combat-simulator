"""Load a trusted scheduler from a Python module, a local directory or a ZIP release."""

from __future__ import annotations

import importlib
import inspect
import sys
import tempfile
import weakref
from contextlib import ExitStack
from dataclasses import dataclass, field
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from types import ModuleType
from typing import Any
from uuid import uuid4
from zipfile import ZipFile

from .host import bind_host

DEFAULT_SCHEDULER = "src.combat.default_scheduler"
_VISION_KEYS = {
    "MinamotoChiyo": ("minamoto_chiyo_fire", "CHIYO_FIRE_SNAPSHOT_KEY", "minamoto_chiyo.fire"),
    "Ruby": ("ruby_ammo", "RUBY_AMMO_SNAPSHOT_KEY", "ruby.ammo"),
    "TushanXiaoyu": ("xiaoyu_fan", "XIAOYU_FAN_SNAPSHOT_KEY", "tushan_xiaoyu.fan"),
}


@dataclass(frozen=True)
class LoadedScheduler:
    """A scheduler and the metadata used by a group of independent simulation worlds."""

    spec: str
    label: str
    repo_root: Path
    scheduler_cls: type[Any]
    meta: dict[str, Any]
    vision_keys: dict[str, str]
    _resources: ExitStack = field(default_factory=ExitStack, repr=False, compare=False)

    def __enter__(self) -> LoadedScheduler:
        return self

    def __exit__(self, *_exc: object) -> None:
        self._resources.close()


def _optional_module(name: str) -> ModuleType | None:
    try:
        return importlib.import_module(name)
    except ModuleNotFoundError as error:
        # Missing optional hooks are fine. A missing dependency *inside* a hook is an error.
        if error.name == name or name.startswith(f"{error.name}."):
            return None
        raise


def _vision_keys(package: str) -> dict[str, str]:
    result = {}
    for char, (file, attr, fallback) in _VISION_KEYS.items():
        module = _optional_module(f"{package}.vision.{file}")
        value = getattr(module, attr, None)
        result[char] = value if isinstance(value, str) else fallback
    return result


def _pick_class(module: ModuleType, explicit: str | None) -> type[Any]:
    from src.combat.base_scheduler import BaseScheduler

    if explicit:
        cls = getattr(module, explicit, None)
        if not inspect.isclass(cls):
            raise TypeError(f"模块 {module.__name__} 中找不到调度器类 {explicit!r}")
        return cls
    local = [
        cls
        for _, cls in inspect.getmembers(module, inspect.isclass)
        if cls.__module__ == module.__name__ and cls is not BaseScheduler and issubclass(cls, BaseScheduler)
    ]
    # Prefer a locally defined subclass over its imported DefaultScheduler base.
    for name in ("EventScheduler", "DefaultScheduler"):
        cls = getattr(module, name, None)
        if inspect.isclass(cls) and (cls in local or not local):
            return cls
    if len(local) == 1:
        return local[0]
    raise TypeError(f"模块 {module.__name__} 中无法确定调度器类，请用 :ClassName 或 --scheduler-class 指定")


def _remove_package(name: str) -> None:
    for key in tuple(sys.modules):
        if key == name or key.startswith(name + "."):
            del sys.modules[key]


def _mount_directory(path: Path, resources: ExitStack) -> str:
    """Resolve relative imports without putting plugin directories on sys.path."""
    name = f"_ap_sim_{uuid4().hex}"
    init = path / "__init__.py"
    spec = spec_from_file_location(name, init, submodule_search_locations=[str(path)])
    if spec is None or spec.loader is None:
        raise ImportError(f"不能加载调度器目录 {path}")
    module = module_from_spec(spec)
    sys.modules[name] = module
    resources.callback(_remove_package, name)
    if init.is_file():
        spec.loader.exec_module(module)
    return name


def _unpack(path: Path, resources: ExitStack) -> Path:
    directory = Path(resources.enter_context(tempfile.TemporaryDirectory(prefix="ap_sim_zip_")))
    with ZipFile(path) as archive:
        archive.extractall(directory)
    children = list(directory.iterdir())
    if len(children) == 1 and children[0].is_dir():
        return children[0]
    return directory


def _resolve_target(target: str, root: Path, resources: ExitStack) -> tuple[str, str]:
    path = Path(target).expanduser()
    if path.suffix.lower() == ".zip":
        return _mount_directory(_unpack(path, resources), resources), path.name
    if path.is_dir():
        directory = path.resolve()
        # Preserve identity checks (type(self) is DefaultScheduler) for OK-AP's own classes.
        if directory.is_relative_to(root / "src"):
            return ".".join(directory.relative_to(root).parts), path.name
        return _mount_directory(directory, resources), path.name
    if "/" in target or "\\" in target:
        raise FileNotFoundError(f"调度器目录不存在 {path}")
    return target, target


def load_scheduler(
    spec: str | Path | None = None,
    *,
    repo_root: str | Path | None = None,
    scheduler_class: str | None = None,
) -> LoadedScheduler:
    """Bind OK-AP and load one scheduler. Use a with block for directory and ZIP plugins."""
    root = bind_host(repo_root)
    raw = str(spec or DEFAULT_SCHEDULER)
    target, _, cls_name = raw.rpartition(":")
    if target and cls_name.isidentifier():
        scheduler_class = scheduler_class or cls_name
    else:
        target = raw

    with ExitStack() as resources:
        name, label = _resolve_target(target, root, resources)
        module = importlib.import_module(name)
        package = name if hasattr(module, "__path__") else module.__package__ or name
        roster = _optional_module(f"{package}.chars.roster")
        registry = getattr(roster, "BEHAVIOR_REGISTRY", None)
        if registry is not None and not registry:
            raise ValueError(f"{label} 的 BEHAVIOR_REGISTRY 为空，无法仿真空白模板。")

        meta = getattr(_optional_module(f"{package}.meta"), "META", None)
        scheduler = _optional_module(f"{package}.scheduler") if name == package else None
        if (
            scheduler is None
            and not scheduler_class
            and isinstance(meta, dict)
            and inspect.isclass(meta.get("scheduler"))
        ):
            cls = meta["scheduler"]
        else:
            cls = _pick_class(scheduler or module, scheduler_class)
        if meta is None:
            from src.combat.meta import META

            meta = META
        loaded = LoadedScheduler(
            spec=raw,
            label=label if label != target else raw,
            repo_root=root,
            scheduler_cls=cls,
            meta={**meta, "scheduler": cls},
            vision_keys=_vision_keys(package),
            _resources=resources.pop_all(),
        )
        if name.startswith("_ap_sim_"):
            weakref.finalize(loaded, loaded._resources.close)
        return loaded
