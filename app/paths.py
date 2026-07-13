from __future__ import annotations

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def inside_root(path: Path) -> Path:
    resolved = path.resolve()
    try:
        resolved.relative_to(ROOT)
    except ValueError as exc:
        raise ValueError(f"拒绝访问工作区之外的路径: {resolved}") from exc
    return resolved


def workspace_path(*parts: str, create_dir: bool = False) -> Path:
    path = inside_root(ROOT.joinpath(*parts))
    if create_dir:
        path.mkdir(parents=True, exist_ok=True)
    return path


def configure_process_environment() -> None:
    cache = workspace_path(".cache", create_dir=True)
    tmp = workspace_path("tmp", create_dir=True)
    os.environ.setdefault("TMP", str(tmp))
    os.environ.setdefault("TEMP", str(tmp))
    os.environ.setdefault("TMPDIR", str(tmp))
    os.environ.setdefault("PIP_CACHE_DIR", str(cache / "pip"))
    os.environ.setdefault("PYTHONPYCACHEPREFIX", str(cache / "pycache"))

