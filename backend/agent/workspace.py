"""工作区路径规则。仅依赖标准库，离线迁移可直接使用。"""
from contextvars import ContextVar
from datetime import datetime
from hashlib import sha256
import os
from pathlib import Path, PureWindowsPath
import re
import stat
from threading import RLock
from uuid import uuid4

from .storage import atomic_write


WORKSPACE_DEFAULT = "默认"
current_workspace: ContextVar[Path | None] = ContextVar("current_workspace", default=None)
file_lock = RLock()
MAX_VERSIONS = 10
_VERSION_ID = re.compile(r"[0-9]{20}-[0-9a-f]{12}")


def check_entry(path: Path, *, directory=False, allow_missing=False):
    """只接受普通目录或独立文件。Windows 目录联接也属于重解析点。"""
    try:
        info = path.lstat()
    except FileNotFoundError:
        if allow_missing:
            return
        raise
    if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise ValueError("工作区不支持链接")
    if stat.S_ISDIR(info.st_mode):
        return
    if directory or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError("工作区路径不可用")


def workspace_path(base: Path, relative: str) -> Path:
    """解析用户相对路径。允许新建子目录，逐级检查已存在的路径。"""
    check_entry(base.parent, directory=True)
    check_entry(base, directory=True)
    relative = relative.replace("\\", "/")
    if relative.startswith("/") or ":" in relative or "\x00" in relative:
        raise ValueError("请使用工作区内的相对路径")
    path = base
    for part in Path(relative).parts:
        if part.startswith(".") or part.endswith((" ", ".")) or PureWindowsPath(part).is_reserved():
            raise ValueError("工作区路径不可用")
        path = path / part
        check_entry(path, allow_missing=True)
    if not path.resolve().is_relative_to(base.resolve()):
        raise ValueError("工作区路径不可用")
    return path


def _history_dir(base: Path, fp: Path):
    # 跟随整个工作区移动。隐藏目录不会出现在普通文件接口或 Agent 工具中。
    relative = fp.resolve().relative_to(base.resolve()).as_posix()
    root = base / ".versions"
    folder = root / sha256(relative.encode()).hexdigest()[:32]
    check_entry(root, directory=True, allow_missing=True)
    check_entry(folder, directory=True, allow_missing=True)
    return folder


def _entries(folder):
    if not folder.exists():
        return []
    items = []
    for item in folder.iterdir():
        if not _VERSION_ID.fullmatch(item.name):
            continue
        check_entry(item)
        if item.is_file():
            items.append(item)
    return sorted(items, reverse=True)


def history(base, fp):
    with file_lock:
        return [{"id": entry.name, "size": entry.stat().st_size,
                 "saved": datetime.strptime(entry.name[:20], "%Y%m%d%H%M%S%f").strftime("%Y-%m-%d %H:%M:%S")}
                for entry in _entries(_history_dir(base, fp))]


def version_bytes(base, fp, version_id):
    with file_lock:
        if not isinstance(version_id, str) or not _VERSION_ID.fullmatch(version_id):
            raise ValueError("版本编号无效")
        entry = _history_dir(base, fp) / version_id
        check_entry(entry)
        if not entry.is_file() or entry.stat().st_size > 2 * 1024 * 1024:
            raise ValueError("无法读取此版本")
        return entry.read_bytes()


def replace_with_history(base, fp, data):
    """旧版落盘失败则原件不动。恢复旧版也保留恢复前的正文。"""
    with file_lock:
        if fp.stat().st_size > 2 * 1024 * 1024 or len(data) > 2 * 1024 * 1024:
            raise ValueError("文件过大，请另存为新文件")
        previous = fp.read_bytes()
        if data == previous:
            return
        folder = _history_dir(base, fp)
        old = _entries(folder)
        snapshot = folder / (datetime.now().strftime("%Y%m%d%H%M%S%f") + "-" + uuid4().hex[:12])
        atomic_write(snapshot, previous)
        try:
            atomic_write(fp, data)
        except OSError:
            snapshot.unlink(missing_ok=True)
            raise
        for entry in old[MAX_VERSIONS - 1:]:
            entry.unlink(missing_ok=True)


def move_with_history(base, source, dest):
    with file_lock:
        before = _history_dir(base, source)
        after = _history_dir(base, dest)
        if after.exists():
            raise FileExistsError
        if os.name == "nt":
            source.rename(dest)
        else:
            os.link(source, dest)
            try:
                source.unlink()
            except OSError:
                dest.unlink()
                raise
        try:
            if before.exists():
                before.rename(after)
        except OSError:
            dest.rename(source)
            raise


def delete_with_history(base, fp):
    with file_lock:
        folder = _history_dir(base, fp)
        for entry in _entries(folder):
            entry.unlink()
        if folder.exists():
            folder.rmdir()
        fp.unlink()


def create_document(base, path, content, overwrite=False):
    with file_lock:
        fp = workspace_path(base, path)
        if not fp.name or fp == base or len(fp.relative_to(base).parts) > 4:
            raise ValueError("请指定文件名，文件夹最多支持 3 层")
        if any(re.search(r'[\x00-\x1f\x7f:*?"<>|]', part) or len(part.encode()) > 230
               for part in fp.relative_to(base).parts):
            raise ValueError("文件名称不支持")
        data = content.encode("utf-8")
        if len(data) > 2 * 1024 * 1024:
            raise ValueError("文档过大")
        if overwrite is True and fp.is_file():
            if fp.stat().st_size > 2 * 1024 * 1024 or "\x00" in fp.read_text(encoding="utf-8-sig"):
                raise ValueError("请另存为新文件")
            replace_with_history(base, fp, data)
            return fp, True
        fp.parent.mkdir(parents=True, exist_ok=True)
        for n in range(201):
            target = fp if n == 0 else fp.with_name(f"{fp.stem} ({n}){fp.suffix}")
            if target.exists() or _history_dir(base, target).exists():
                continue
            try:
                out = target.open("xb")
            except FileExistsError:
                continue
            try:
                with out:
                    out.write(data)
            except OSError:
                target.unlink(missing_ok=True)
                raise
            return target, False
        raise ValueError("同名文件过多，请更换名称")
