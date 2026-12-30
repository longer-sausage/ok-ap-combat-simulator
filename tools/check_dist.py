"""Check the files shipped by both build targets, including builds with local exports present."""

from pathlib import Path, PurePosixPath
from tarfile import open as open_tar
from zipfile import ZipFile

PACKAGE = "ok_ap_combat_simulator"


def check_contents(names: set[str], *, source: bool) -> None:
    root = f"src/{PACKAGE}" if source else PACKAGE
    if f"{root}/__init__.py" not in names:
        raise ValueError("发布包缺少模拟器代码")
    for name in names:
        path = PurePosixPath(name)
        if path.parts[0] in {"vendor", "reports", "logs", ".venv", "cache"}:
            raise ValueError(f"打包了本地文件 {name}")
        if path.suffix.lower() in {".json", ".zip", ".r", ".bytes"}:
            raise ValueError(f"发布包包含本地缓存或解包数据 {name}")


def main() -> None:
    dist = Path("dist")
    for pattern in ("*.tar.gz", "*.whl"):
        builds = list(dist.glob(pattern))
        if not builds:
            raise SystemExit(f"未找到 dist/{pattern}，请先执行 uv build")
        for path in builds:
            if path.suffix == ".whl":
                with ZipFile(path) as wheel:
                    check_contents({file.filename for file in wheel.infolist() if not file.is_dir()}, source=False)
            else:
                with open_tar(path, "r:gz") as archive:
                    # Source archives have a single project-version directory at the top level.
                    check_contents({file.name.partition("/")[2] for file in archive if file.isfile()}, source=True)
            print(f"OK {path}")


if __name__ == "__main__":
    main()
