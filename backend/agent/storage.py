"""同目录暂存，写完并刷新后才替换旧文件。"""
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import RLock


storage_lock = RLock()


def atomic_write(path, raw: bytes):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with storage_lock:
        tmp = NamedTemporaryFile(dir=path.parent, prefix=".saving-", delete=False)
        try:
            with tmp:
                tmp.write(raw)
                tmp.flush()
                os.fsync(tmp.fileno())
            os.replace(tmp.name, path)
        finally:
            Path(tmp.name).unlink(missing_ok=True)


def save_json(path, obj):
    with storage_lock:
        atomic_write(path, json.dumps(obj, ensure_ascii=False, indent=2).encode("utf-8"))
