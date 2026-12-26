"""AI 打轴仅允许清理自建环境和注册表管理的模型。"""

import shutil
import stat
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from strange_uta_game.messages import ui_text

from .models import MANIFEST_NAME, ModelRegistry
from .runtime import INSTALL_LOG_NAME


@dataclass(frozen=True)
class DeletionTarget:
    path: Path
    device: int
    inode: int


def _direct_child(root: Path, target: Path) -> Optional[DeletionTarget]:
    """确认是实际子目录，拒绝根目录、符号链接和 Windows 联接点。"""
    try:
        if target.parent != root or target.name.strip(" .") == "":
            return None
        info = target.lstat()
        if not stat.S_ISDIR(info.st_mode) or (
            getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
        ):
            return None
        path = target.resolve(strict=True)
        if path.parent == root.resolve(strict=True) and path.name == target.name:
            return DeletionTarget(path, info.st_dev, info.st_ino)
    except (OSError, RuntimeError, ValueError):
        pass
    return None


def runtime_target(
    model_root: Path, python: str, managed_python: str
) -> Optional[DeletionTarget]:
    root = model_root.parent
    target = _direct_child(root, root / "ai_runtime")
    if target is None or not (target.path / INSTALL_LOG_NAME).is_file():
        return None
    try:
        # 即使共享解释器通过另一个路径指向本目录，也不能删除。
        for protected in (model_root, sys.executable, managed_python):
            if protected and Path(protected).resolve().is_relative_to(target.path):
                return None
        if python:
            expected = [
                root / "ai_runtime" / suffix for suffix in (
                    "Scripts/python.exe", "bin/python", "runtime/python.exe",
                    "runtime/bin/python",
                )
            ]
            if Path(python) not in expected:
                return None
        if (target.path / "pyvenv.cfg").is_file() or (target.path / "runtime").is_dir():
            return target
    except (OSError, RuntimeError, ValueError):
        pass
    return None


def model_target(registry: ModelRegistry, model_id: str) -> Optional[DeletionTarget]:
    target = _direct_child(registry.root, registry.model_dir(model_id))
    if target is None:
        return None
    try:
        if (target.path / MANIFEST_NAME).is_symlink():
            return None
        manifest = registry.read_manifest(model_id)
        if manifest and manifest.model_id == model_id:
            return target
    except (AttributeError, TypeError, ValueError, OSError):
        pass
    return None


def remove_confirmed(confirmed: DeletionTarget, current: Optional[DeletionTarget]) -> None:
    if current != confirmed:
        raise ValueError(ui_text("删除目标已变更，请刷新后重试。"))
    shutil.rmtree(confirmed.path)
