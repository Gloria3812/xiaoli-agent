"""消息和提取任务共用 sessions.json。每账号按顺序处理，任务只保存消息位置。"""
from datetime import datetime
import threading
import time

from . import runtime, tools, todo
from .storage import storage_lock

_slots = threading.BoundedSemaphore(4)


def commit_reply(ctx, sid, messages, user_index, epoch, provider):
    now = datetime.now().isoformat(timespec="seconds")
    with storage_lock:
        session = ctx.sessions.sessions[sid]
        pending = list(session.get("pending", []))
        index = len(messages) - 1
        if (user_index is not None and index > user_index and messages[index]["role"] == "assistant"
                and messages[index].get("content") and not any(j["reply"] == index for j in pending)):
            pending.append({"user": user_index, "reply": index, "epoch": epoch,
                            "provider": provider, "at": now, "memory": 0, "todo": 0})
        ctx.sessions.commit(sid, messages=messages, updated_at=now, pending=pending)
        ctx.understanding_dirty = True


def _next(ctx):
    now = time.time()
    waiting = set()
    with storage_lock:
        for sid, session in ctx.sessions.sessions.items():
            for job in session.get("pending", []):
                for kind in ("memory", "todo"):
                    attempts = job[kind]
                    if attempts is None or attempts >= 3:
                        continue
                    if kind in waiting:
                        continue
                    if job.get(kind + "_next", 0) > now:
                        waiting.add(kind)
                        continue
                    return sid, session, job, kind
    return None


def _replace(ctx, sid, job, **changes):
    updated = {**job, **changes}
    pending = [updated if j["reply"] == job["reply"] else j
               for j in ctx.sessions.sessions[sid]["pending"]]
    pending = [j for j in pending if j["memory"] is not None or j["todo"] is not None]
    ctx.sessions.commit(sid, pending=pending)
    return updated


def _extract(ctx, sid, job, kind, messages, normalize):
    user, answer = (messages[job[key]]["content"] for key in ("user", "reply"))
    key = f"{sid}/{job['reply']}"
    client = ctx.llm
    if ctx.settings.get("provider_epoch") != job["provider"]:
        return
    if kind == "memory":
        if (ctx.settings.get("memory_epoch") != job["epoch"] or
                any(m.get("job_id") == key for m in ctx.memory.memories)):
            return
        revision = ctx.memory.revision
        with runtime.call("memory"):
            result = ctx.memory.judge(user, answer, client=client)
            if result.get("action") not in ("create", "update", "skip"):
                raise ValueError("memory response")
        with storage_lock:
            if ctx.settings.get("memory_epoch") == job["epoch"]:
                ctx.memory.apply(result, expected_revision=revision, job_id=key)
        return
    existing = tools._load_todos()
    if any(t.get("job_id") == key for t in existing):
        return
    with runtime.call("todo"):
        known = [{k: t.get(k) for k in ("title", "done", "due")} for t in existing[-80:]]
        when = job.get("at", "")
        result = todo.detect_todos(user, answer, known, client=client, reference_time=when)
        if not isinstance(result, dict) or type(result.get("has_todo")) is not bool:
            raise ValueError("todo response")
    if not result.get("has_todo"):
        return
    with storage_lock:
        rows = tools._load_todos()
        titles = {t["title"] for t in rows if not t.get("done") or t not in existing}
        next_id = max((int(t["id"]) for t in rows), default=0)
        additions = []
        for t in result.get("todos", []):
            title = normalize(str(t.get("title") or ""))[:200]
            if not title or title in titles:
                continue
            next_id += 1
            titles.add(title)
            additions.append({"id": next_id, "job_id": key, "title": title, "done": False,
                              "due": str(t.get("due") or "")[:19],
                              "created_at": datetime.now().isoformat(timespec="seconds")})
        if additions:
            tools._save_todos(rows + additions)


def drain(ctx, normalize):
    with runtime.user_scope(ctx):
        while ctx.has_key:
            item = _next(ctx)
            if not item:
                return
            sid, session, job, kind = item
            with storage_lock:
                # 先记下尝试次数，进程中断也不能无限消耗调用额度。
                job = _replace(ctx, sid, job, **{kind: job[kind] + 1})
            try:
                _extract(ctx, sid, job, kind, session["messages"], normalize)
            except Exception:
                runtime.count(kind + "_job_failed")
                if job[kind] < 3:
                    with storage_lock:
                        _replace(ctx, sid, job, **{kind + "_next": time.time() + 30 * job[kind]})
                    continue
            with storage_lock:
                _replace(ctx, sid, job, **{kind: None})


def schedule(ctx, normalize):
    if not ctx.has_key or not _next(ctx) or not ctx.jobs_lock.acquire(blocking=False):
        return
    if not _slots.acquire(blocking=False):
        ctx.jobs_lock.release()
        return

    def run():
        try:
            drain(ctx, normalize)
        except Exception as exc:
            print(f"后台任务暂缓 {type(exc).__name__}")
        finally:
            ctx.jobs_lock.release()
            _slots.release()

    try:
        threading.Thread(target=run, daemon=True).start()
    except RuntimeError:
        ctx.jobs_lock.release()
        _slots.release()
        runtime.count("worker_start_failed")
