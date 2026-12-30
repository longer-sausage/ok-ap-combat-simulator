"""Versioned, user-writable simulation data. No tables are installed with the package."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sys
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from filelock import FileLock

from .host import current_host

# Bump when the extraction rules or output format change for an existing game release.
CACHE_SCHEMA = 1
TABLE = "replay_data.json"
GOLDEN = "golden_behavior_traces.json"
_INDEX = "manifest.json"


def cache_root() -> Path:
    if custom := os.environ.get("AP_SIM_CACHE_DIR"):
        return Path(custom).expanduser().resolve()
    src = Path(__file__).resolve().parent.parent
    if src.name == "src" and (src.parent / "pyproject.toml").is_file():
        return src.parent / "cache" / "combat"
    local = Path(os.environ.get("LOCALAPPDATA") or Path.home() / ".cache")
    return local / "ok-ap-combat-simulator" / "combat"


def _encode(data: dict) -> bytes:
    return (json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode()


def publish(directory: Path, outputs: dict[str, dict]) -> None:
    """Stage in the destination filesystem and roll back a partial replacement on error."""
    directory.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=directory) as td:
        stage = Path(td)
        pending = []
        for name, data in outputs.items():
            content = _encode(data)
            target = directory / name
            if target.is_file() and target.read_bytes() == content:
                continue
            if target.exists():
                shutil.copy2(target, stage / (name + ".bak"))
            (stage / name).write_bytes(content)
            pending.append(name)
        applied = []
        try:
            for name in pending:
                (stage / name).replace(directory / name)
                applied.append(name)
        except OSError:
            for name in reversed(applied):
                backup = stage / (name + ".bak")
                if backup.is_file():
                    backup.replace(directory / name)
                else:
                    (directory / name).unlink()
            raise


@dataclass(frozen=True)
class DataCache:
    root: Path
    version: int
    unity_version: int

    @property
    def directory(self) -> Path:
        return self.root / "cn" / f"{self.version}-{self.unity_version}" / f"v{CACHE_SCHEMA}"

    def lock(self) -> FileLock:
        self.directory.mkdir(parents=True, exist_ok=True)
        return FileLock(self.directory / ".build.lock")

    def _metadata(self) -> dict:
        try:
            meta = json.loads((self.directory / _INDEX).read_bytes())
        except (FileNotFoundError, ValueError):
            return {}
        return meta if isinstance(meta, dict) and meta.get("schema") == CACHE_SCHEMA else {}

    def read(self, name: str) -> dict | None:
        """A missing, truncated, modified or mismatched file is a cache miss."""
        try:
            expected = self._metadata().get(name)
            if not expected:
                return None
            content = (self.directory / name).read_bytes()
            if hashlib.sha256(content).hexdigest() != expected:
                return None
            data = json.loads(content)
            if not isinstance(data, dict):
                return None
            if name == TABLE and (data.get("version"), data.get("unity_version")) != (self.version, self.unity_version):
                return None
            return data
        except (FileNotFoundError, ValueError):
            return None

    def store(self, data: dict, golden: dict | None = None) -> None:
        """Call under the release lock. Publish the manifest last."""
        if (data["version"], data["unity_version"]) != (self.version, self.unity_version):
            raise ValueError("提取结果与目标版本不一致")
        outputs = {TABLE: data}
        if golden is not None:
            outputs[GOLDEN] = golden
        meta = {name: hashlib.sha256(_encode(value)).hexdigest() for name, value in outputs.items()}
        # Rebuilding a missing table must not discard an approved baseline for the exact same inputs.
        previous = self._metadata()
        if golden is None and previous.get(TABLE) == meta[TABLE] and self.read(GOLDEN) is not None:
            meta[GOLDEN] = previous[GOLDEN]
        publish(self.directory, {**outputs, _INDEX: {"schema": CACHE_SCHEMA, **meta}})

    def load(self, builder: Callable[[], dict]) -> dict:
        if (data := self.read(TABLE)) is not None:
            return data
        with self.lock():
            # A different process may have populated the cache while this one waited.
            if (data := self.read(TABLE)) is not None:
                return data
            print(
                f"正在生成国服战斗缓存 {self.version}/{self.unity_version}，优先使用 OK-AP 本地资源。",
                file=sys.stderr,
                flush=True,
            )
            data = builder()
            self.store(data)
            return data

    def select(self, explicit: bool) -> None:
        selection = {"version": self.version, "unity_version": self.unity_version} if explicit else {}
        publish(self.root, {"active.json": selection})


def active_cache() -> DataCache:
    root = cache_root()
    try:
        selection = json.loads((root / "active.json").read_bytes())
        if selection:
            version, unity = int(selection["version"]), int(selection["unity_version"])
            if version > 0 and unity > 0:
                return DataCache(root, version, unity)
    except (FileNotFoundError, ValueError, KeyError, TypeError, OverflowError):
        pass
    current_host()
    from tools.game_cdn import RELEASES

    release = RELEASES["cn"]
    return DataCache(root, int(release.version), int(release.texture_version))
