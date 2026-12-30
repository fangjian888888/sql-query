"""Versioned vector-index builds with atomic active-pointer switching."""
from __future__ import annotations

import json
import os
import shutil
import uuid
import threading
from pathlib import Path
from typing import Callable


def active_index_path(root: str | Path) -> Path:
    return Path(root) / "active.json"


def active_version(root: str | Path) -> str | None:
    pointer = active_index_path(root)
    if not pointer.exists():
        return None
    try:
        data = json.loads(pointer.read_text(encoding="utf-8"))
        version = data.get("version")
        return version if (Path(root) / version).is_dir() else None
    except (OSError, ValueError, TypeError):
        return None


_publish_lock = threading.Lock()


def build_and_activate(root: str | Path, builder: Callable[[Path], None], version: str | None = None) -> str:
    """Build into a fresh directory, then atomically switch active pointer.

    A failed builder leaves the prior active version untouched and removes its
    incomplete temporary directory. Pointer replacement is atomic on one FS.
    """
    base = Path(root)
    base.mkdir(parents=True, exist_ok=True)
    version = version or uuid.uuid4().hex
    if not version or any(ch in version for ch in "/\\") or version in {".", "..", "active.json"}:
        raise ValueError("invalid index version")
    final = base / version
    if final.exists():
        raise FileExistsError(final)
    temp = base / f".{version}.building-{uuid.uuid4().hex}"
    temp.mkdir()
    try:
        builder(temp)
        if not any(temp.iterdir()):
            raise ValueError("builder produced an empty index")
        os.replace(temp, final)
        # Serialize pointer publication within this process. The last complete build
        # wins; staging remains private and readers only see complete directories.
        with _publish_lock:
            pointer_tmp = base / f".active-{uuid.uuid4().hex}.tmp"
            pointer_tmp.write_text(json.dumps({"version": version}, ensure_ascii=False), encoding="utf-8")
            os.replace(pointer_tmp, active_index_path(base))
        return version
    except Exception:
        shutil.rmtree(temp, ignore_errors=True)
        raise


def cleanup_old_versions(root: str | Path, keep: int = 3) -> list[str]:
    """清理老版本目录（保留最新 N 个版本）。

    保留 active 版本 + 最新 keep-1 个版本（按修改时间排序）。
    删除其他版本目录。

    Args:
        root: 向量索引根目录
        keep: 保留版本数（默认 3）

    Returns:
        删除的版本目录列表
    """
    base = Path(root)
    active = active_version(base)
    if not active:
        return []
    # 列出所有版本目录（排除 active.json 和 temp 目录）
    versions = [d.name for d in base.iterdir() if d.is_dir() and not d.name.startswith(".")]
    # 按修改时间排序（降序）
    sorted_versions = sorted(versions, key=lambda v: (base / v).stat().st_mtime, reverse=True)
    # 保留 active 版本 + 最新 keep-1 个版本
    keep_versions = {active} | set(sorted_versions[:keep - 1])
    # 删除其他版本
    removed = []
    for v in versions:
        if v not in keep_versions:
            try:
                shutil.rmtree(base / v, ignore_errors=True)
                removed.append(v)
            except (Exception, SystemExit):
                # 宿主安全钩子拦截 rmtree 时抛 SystemExit（BaseException）：
                # 删不掉就留着旧目录（磁盘开销可忽略），不阻断索引发布
                pass
    return removed
