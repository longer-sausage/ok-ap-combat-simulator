"""Subprocess helpers that exercise the installed package."""

import os
import subprocess
import sys
from pathlib import Path


def run_cli(
    *args: str, check: bool = False, cwd: Path | None = None, env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    environment = os.environ.copy()
    environment.pop("AP_SCHEDULER", None)
    environment.update(env or {})
    result = subprocess.run(
        [sys.executable, "-m", "ok_ap_combat_simulator", *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        env=environment,
        cwd=cwd,
    )
    if check and result.returncode:
        raise AssertionError(f"{args!r} exited with {result.returncode}\n{result.stdout}\n{result.stderr}")
    return result
