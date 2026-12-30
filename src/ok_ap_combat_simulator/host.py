"""Locate the OK-AP checkout and bind its absolute ``src.*`` imports once."""

from __future__ import annotations

import os
import sys
from pathlib import Path

_SUBMODULE = Path("vendor", "ok-ap")
_COMBAT = Path("src", "combat", "combat.py")
_bound_root: Path | None = None


def current_host() -> Path:
    """Reuse the checkout selected by --repo-root or the scheduler, even outside the source tree."""
    return _bound_root or bind_host()


def resolve_repo_root(explicit: str | Path | None = None) -> Path:
    """Use the requested checkout, then the source tree's submodule or the working directory."""
    requested = explicit or os.environ.get("AP_REPO_ROOT")
    if requested:
        candidates = [Path(requested).expanduser()]
    else:
        package = Path(__file__).resolve().parent
        candidates = [Path.cwd() / _SUBMODULE, Path.cwd()]
        if package.parent.name == "src":
            candidates.insert(0, package.parent.parent / _SUBMODULE)

    for root in candidates:
        if (root / _COMBAT).is_file():
            return root.resolve()
    searched = ", ".join(str(p) for p in candidates)
    raise FileNotFoundError(
        f"未找到 OK-AP 的 {_COMBAT}（已检查 {searched}）。"
        "请运行 git submodule update --init vendor/ok-ap，或用 --repo-root / AP_REPO_ROOT 指定已有仓库。"
    )


def bind_host(repo_root: str | Path | None = None) -> Path:
    """OK-AP uses a top-level src package, so two different checkouts must never be mixed."""
    global _bound_root
    root = resolve_repo_root(repo_root)
    existing = sys.modules.get("src")
    if existing is not None:
        origin = getattr(existing, "__file__", None)
        if not origin or Path(origin).resolve().parent != root / "src":
            raise RuntimeError(f"当前进程已加载另一份 src 包（{origin}）。请在新进程中使用 {root}。")
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))
    _bound_root = root
    return root
