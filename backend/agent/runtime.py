"""线程内账号上下文和匿名运行计数。只保留固定分类的汇总数据。"""
from collections import defaultdict, deque
from contextlib import contextmanager
from contextvars import ContextVar
import threading
import time

from .workspace import current_workspace

current_user = ContextVar("current_user", default=None)
_lock = threading.Lock()
_times = defaultdict(lambda: deque(maxlen=512))
_counts = defaultdict(int)


@contextmanager
def user_scope(ctx):
    user = current_user.set(ctx)
    directory = current_workspace.set(ctx.workspace_dir)
    try:
        yield
    finally:
        current_workspace.reset(directory)
        current_user.reset(user)


def count(key, amount=1):
    with _lock:
        _counts[key] += amount


def duration(key, start):
    with _lock:
        _times[key].append(round(1000 * (time.monotonic() - start), 2))


@contextmanager
def call(kind):
    start = time.monotonic()
    count(kind)
    try:
        yield
    except Exception:
        count(kind + "_failed")
        raise
    finally:
        duration(kind, start)


def snapshot():
    with _lock:
        summary = {}
        for name, values in _times.items():
            xs = sorted(values)
            summary[name] = {"n": len(xs), "p95_ms": xs[(95 * len(xs) - 1) // 100]}
        return {"counts": dict(_counts), "timing": summary}
