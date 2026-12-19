"""预览旧文档迁移。停服后加 --apply 执行，保留用户根目录中的原件。"""
import argparse
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
from tempfile import NamedTemporaryFile

from agent.workspace import WORKSPACE_DEFAULT, check_entry, workspace_path


# 仅自动接收常用文档。账号、模型配置、内部状态和未知类型留在原位。
DOCUMENTS = {
    ".txt", ".md", ".markdown", ".rst", ".rtf", ".csv", ".tsv", ".pdf",
    ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".odt", ".ods", ".html", ".htm",
}
RECEIPT = ".workspace-import-v1"


def digest(path: Path) -> str:
    value = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            value.update(chunk)
    return value.hexdigest()


def destination(folder: Path, source: Path, checksum: str):
    for number in range(1000):
        name = source.name if not number else f"{source.stem}（旧文件{number}）{source.suffix}"
        target = folder / name
        if not os.path.lexists(target):
            return target
        check_entry(target)
        if target.is_file() and digest(target) == checksum:
            return None
    raise ValueError("同名文件过多")


def publish(source: Path, target: Path, checksum: str):
    # 同目录暂存，核验内容后以不覆盖既有文件的方式发布。
    with NamedTemporaryFile(dir=target.parent, prefix=".import-", delete=False) as tmp:
        staged = Path(tmp.name)
    try:
        shutil.copyfile(source, staged)
        if digest(staged) != checksum or digest(source) != checksum:
            raise ValueError("复制期间原件发生变化")
        info = source.stat()
        os.utime(staged, ns=(info.st_atime_ns, info.st_mtime_ns))
        if os.name == "nt":
            # Windows 的 rename 在目标已存在时会失败，且不要求支持硬链接。
            staged.rename(target)
        else:
            os.link(staged, target)
    finally:
        staged.unlink(missing_ok=True)


def migrate_user(home: Path, apply: bool, counts: Counter):
    check_entry(home, directory=True)
    folder = home / WORKSPACE_DEFAULT
    check_entry(folder, directory=True, allow_missing=True)
    receipt = home / RECEIPT
    check_entry(receipt, allow_missing=True)
    imported = set(receipt.read_text(encoding="ascii").splitlines()) if receipt.exists() else set()
    for source in sorted(home.iterdir()):
        if source.name.startswith((".", "~$")) or "\\" in source.name or source.suffix.lower() not in DOCUMENTS:
            continue
        try:
            workspace_path(home, source.name)
            if not source.is_file():
                continue
            checksum = digest(source)
            key = hashlib.sha256(os.fsencode(source.name) + bytes.fromhex(checksum)).hexdigest()
            if key in imported:
                counts["recorded"] += 1
                continue
            target = destination(folder, source, checksum)
            if target is not None and target.name != source.name:
                counts["renamed"] += 1
            if apply:
                if target is not None:
                    folder.mkdir(exist_ok=True)
                    check_entry(folder, directory=True)
                    publish(source, target, checksum)
                with receipt.open("a", encoding="ascii") as log:
                    log.write(key + "\n")
            counts["identical" if target is None else "copied" if apply else "planned"] += 1
        except (OSError, ValueError):
            counts["blocked"] += 1


def migrate(data: Path, apply=False):
    counts = Counter()
    check_entry(data, directory=True)
    check_entry(data / "users", directory=True)
    check_entry(data / "users.json")
    accounts = json.loads((data / "users.json").read_text(encoding="utf-8"))["users"]
    for uid in accounts.keys():
        if not re.fullmatch(r"[a-f0-9]{12}", uid):
            counts["blocked"] += 1
            continue
        try:
            migrate_user(data / "users" / uid, apply, counts)
        except (OSError, ValueError):
            counts["blocked"] += 1
    return counts


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="执行复制，不删除原件")
    parser.add_argument("--data-dir", type=Path, default=Path(__file__).resolve().parent / "data")
    args = parser.parse_args()
    try:
        result = migrate(args.data_dir, args.apply)
    except (OSError, ValueError, KeyError, AttributeError):
        parser.exit(2, "无法读取用户目录或账号索引，请核对数据目录和权限。\n")
    print("执行" if args.apply else "只读预览",
          "待复制", result["planned"], "已复制", result["copied"],
          "其中需改名", result["renamed"], "同内容", result["identical"],
          "已迁移", result["recorded"], "需检查", result["blocked"])
    raise SystemExit(1 if result["blocked"] else 0)
