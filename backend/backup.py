"""小璃离线备份与恢复。只向不存在的新目录写入，使用受保护的本地存储。"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory

from agent.storage import save_json
from agent.workspace import check_entry


ROOTS = ("backend/data", "backend/knowledge", "custom-themes", "music")
ACCOUNT_FILE = "backend/data/users.json"
MANIFEST = "manifest.json"


def _digest(path):
    checksum = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            checksum.update(block)
    return checksum.hexdigest()


def _accounts(root):
    data = json.loads((root / ACCOUNT_FILE).read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("users"), dict):
        raise ValueError("账号索引异常")
    return data


def _scan(root):
    """仅枚举指定数据目录，不从外部清单接受文件路径。"""
    entries = {}
    check_entry(root, directory=True)
    check_entry(root / "backend", directory=True)

    def visit(path):
        check_entry(path)
        key = path.relative_to(root).as_posix()
        if path.is_dir():
            entries[key] = None
            for item in path.iterdir():
                visit(item)
        else:
            entries[key] = _digest(path)

    for name in ROOTS:
        path = root / name
        check_entry(path, directory=True, allow_missing=True)
        if path.exists():
            visit(path)
    if ACCOUNT_FILE not in entries:
        raise ValueError("未找到账号索引")
    _accounts(root)
    return entries


def verify(folder):
    check_entry(folder, directory=True)
    check_entry(folder / MANIFEST)
    manifest = json.loads((folder / MANIFEST).read_text(encoding="utf-8"))
    actual = _scan(folder / "payload")
    if not isinstance(manifest, dict) or manifest.get("format") != 1 or manifest.get("files") != actual:
        raise ValueError("备份校验失败")
    return actual


def transfer(source, target, *, restore=False):
    source = Path(source).resolve(strict=True)
    target = Path(target).absolute()
    if target.exists() or target.is_symlink():
        raise FileExistsError("请指定不存在的目录")
    target = target.resolve()
    if target.is_relative_to(source) or source.is_relative_to(target):
        raise ValueError("源目录和目标目录不能嵌套")
    expected = verify(source) if restore else _scan(source)
    origin = source / "payload" if restore else source
    target.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=target.parent, prefix=".xiaoli-") as temp:
        stage = Path(temp) / "stage"
        stage.mkdir(mode=0o700)
        payload = stage if restore else stage / "payload"
        copied = dict(expected)
        for name, checksum in expected.items():
            dest = payload / name
            if checksum is None:
                dest.mkdir(parents=True, exist_ok=True, mode=0o700)
                continue
            check_entry(origin / name)
            if name == ACCOUNT_FILE:
                # 归档中也不要保留可用的登录令牌。
                accounts = _accounts(origin)
                accounts["tokens"] = {}
                save_json(dest, accounts)
                if _accounts(payload) != accounts:
                    raise ValueError("账号复制异常")
                copied[name] = _digest(dest)
            else:
                shutil.copyfile(origin / name, dest)
            dest.chmod(0o600)
        if _scan(payload) != copied or _scan(origin) != expected:
            raise ValueError("备份期间源数据变化或复制校验失败")
        if not restore:
            save_json(stage / MANIFEST, {"format": 1, "files": copied})
            verify(stage)
        if target.exists() or target.is_symlink():
            raise FileExistsError("目标目录已存在")
        stage.rename(target)
    return copied


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="mode", required=True)
    create = sub.add_parser("create", help="停服后备份至项目之外的新目录")
    create.add_argument("target", type=Path)
    create.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    sub.add_parser("verify", help="核对清单和全部文件").add_argument("source", type=Path)
    restore = sub.add_parser("restore", help="恢复至新目录并清除旧登录令牌")
    restore.add_argument("source", type=Path)
    restore.add_argument("target", type=Path)
    args = parser.parse_args()
    try:
        if args.mode == "verify":
            result = verify(args.source)
        elif args.mode == "create":
            result = transfer(args.root, args.target)
        else:
            result = transfer(args.source, args.target, restore=True)
    except (ValueError, OSError) as exc:
        parser.exit(1, f"操作未完成（{type(exc).__name__}）。请检查目录、权限、特殊链接和备份完整性。\n")
    print(f"{args.mode} 完成，共校验 {sum(v is not None for v in result.values())} 个文件")


if __name__ == "__main__":
    main()
