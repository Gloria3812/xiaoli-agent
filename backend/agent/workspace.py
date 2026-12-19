"""工作区路径规则。仅依赖标准库，离线迁移可直接使用。"""
from contextvars import ContextVar
from pathlib import Path, PureWindowsPath
import stat


WORKSPACE_DEFAULT = "默认"
current_workspace: ContextVar[Path | None] = ContextVar("current_workspace", default=None)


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
