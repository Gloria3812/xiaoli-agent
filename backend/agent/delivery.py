"""按账号记录站内和 SMTP 投递结果。仅单进程调度，网络调用期间释放存储锁。"""
from datetime import datetime
import json
import time

from . import emailer
from .storage import save_json, storage_lock

KINDS = ("todo", "news", "encourage")
CHANNELS = ("app", "email")


def preferences(ctx):
    settings = ctx.settings.get("notifications")
    return {kind: {c: bool(settings and settings[kind][c]) for c in CHANNELS} for kind in KINDS}


def _load(ctx):
    path = ctx.dir / "delivery.json"
    try:
        return json.loads(path.read_text(encoding="utf8"))
    except FileNotFoundError:
        return {}


def _save(ctx, records):
    # 至少覆盖待办 24 小时补发窗口及当日资讯，避免截断收件箱后重复发送。
    start = time.time() - 7 * 86400
    save_json(ctx.dir / "delivery.json", {k: v for k, v in records.items() if v["created"] >= start})


def _matches(ctx, todo):
    with open(ctx.todos_file, encoding="utf8") as stream:
        rows = json.load(stream)
    return any(not t.get("done") and not t.get("reminded_at") and
               all(t.get(k) == todo.get(k) for k in ("id", "due", "title", "created_at", "schedule"))
               for t in rows)


def cancel_retries(ctx, *, profile_change=False):
    """账号关闭邮件或用户修正画像后，取消仍在等待的旧投递。"""
    with storage_lock:
        rows = _load(ctx)
        prefs = preferences(ctx)
        changed = False
        for row in rows.values():
            if row["email"] != "failed" or "next" not in row:
                continue
            kind = row["kind"]
            if not prefs[kind]["email"] or (profile_change and kind != "todo"):
                row["email"] = "cancelled"
                row.pop("retry", None)
                row.pop("next", None)
                changed = True
        if changed:
            _save(ctx, rows)


def deliver(ctx, kind, title, body, todo=None, retry_key=None, revision=None):
    day = datetime.now().date().isoformat()
    event = retry_key or json.dumps([kind, [todo.get(k) for k in ("id", "created_at", "due", "schedule")]
                                    if todo else day], ensure_ascii=False)
    with storage_lock:
        if revision is not None and revision != ctx.memory.revision:
            return False
        pref = preferences(ctx)[kind]
        if not any(pref.values()) or (todo and not _matches(ctx, todo)):
            return False
        rows = _load(ctx)
        row = rows.get(event)
        if retry_key and (not row or not row.get("retry")):
            return False
        if not row:
            row = rows[event] = {"created": time.time(), "day": day, "kind": kind,
                                 "app": "pending" if pref["app"] else "off",
                                 "email": "pending" if pref["email"] else "off", "attempts": 0}
        if row["app"] == "pending" and pref["app"]:
            # 进程在写收件箱后中断时，依据事件标识恢复。
            if not any((i.get("data") or {}).get("event") == event for i in ctx.inbox.items):
                ctx.inbox.push("reminder" if todo else kind, title, body, {"event": event})
            row["app"] = "sent"
            _save(ctx, rows)
        if row["email"] in ("off", "accepted", "cancelled"):
            return row["app"] == "sent" or row["email"] == "accepted"
        if row["email"] not in ("pending", "failed") or row["attempts"] >= 3 or time.time() < row.get("next", 0):
            return False
        settings = dict(ctx.settings.data)
        receiver = emailer.get_receiver_email(settings)
        if not pref["email"] or receiver != row.get("receiver", receiver):
            row["email"] = "cancelled"
            row.pop("retry", None)
            _save(ctx, rows)
            return row["app"] == "sent"
        # 若进程在 SMTP 提交时崩溃，持久化的 unknown 禁止重发。
        row.update(email="unknown", attempts=row["attempts"] + 1)
        row.pop("retry", None)
        row.pop("next", None)
        _save(ctx, rows)
    status = emailer.deliver_email("小璃 · " + title, emailer.md_to_html(body), settings)
    with storage_lock:
        rows = _load(ctx)
        row = rows[event]
        row["email"] = status
        if status == "failed" and (not preferences(ctx)[kind]["email"] or
                                   (revision is not None and ctx.memory.revision != revision)):
            row["email"] = "cancelled"
        elif status == "failed" and row["attempts"] < 3:
            row.update(receiver=receiver, next=time.time() + 300 * row["attempts"])
            if not todo:
                row["retry"] = [title, body]
        _save(ctx, rows)
    return status == "accepted"


def retry_daily(ctx):
    for key, row in _load(ctx).items():
        if row.get("retry") and row["day"] == datetime.now().date().isoformat() and row["next"] <= time.time():
            deliver(ctx, row["kind"], *row["retry"], retry_key=key, revision=ctx.memory.revision)


def history(ctx):
    result = []
    for row in sorted(_load(ctx).values(), key=lambda r: -r["created"])[:50]:
        result.append({k: row[k] for k in ("kind", "app", "email", "created", "attempts")})
    return result
