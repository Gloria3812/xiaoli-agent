"""同目录暂存，写完并刷新后才替换旧文件。"""
import json
import os
import time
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
            # Windows 上短暂的读句柄可能阻止替换。只重试共享冲突，仍保留原子替换。
            for delay in (0.01, 0.02, 0.04, 0.08, None):
                try:
                    os.replace(tmp.name, path)
                    break
                except PermissionError as exc:
                    if delay is None or getattr(exc, "winerror", None) not in (5, 32, 33):
                        raise
                    time.sleep(delay)
        finally:
            Path(tmp.name).unlink(missing_ok=True)


def save_json(path, obj):
    with storage_lock:
        atomic_write(path, json.dumps(obj, ensure_ascii=False, indent=2).encode("utf-8"))
