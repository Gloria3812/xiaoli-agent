"""从仓库根目录执行 python -B backend/test_safety.py，测试仅使用临时副本。"""
import asyncio
import contextlib
import io
import json
import logging
import os
from pathlib import Path
import secrets
import shutil
import sys
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, patch


def expect_error(error, func, *args, **kwargs):
    try:
        func(*args, **kwargs)
    except error:
        return
    raise AssertionError(f"{func.__name__} 应当拒绝本次操作")


def exercise(root, loop):
    import main as app
    import backup
    from agent import config, storage, workspace
    from agent.rag import RAGKnowledge

    assert root / "backend/data" == app.DATA
    original_load = RAGKnowledge.auto_load
    RAGKnowledge.auto_load = lambda self: None
    config.DS_API_KEY = secrets.token_hex(16)
    password = secrets.token_hex(16)
    uid, _ = app.users.register("sample-a", password)
    other, _ = app.users.register("sample-b", password)
    token, _ = app.users.login("sample-a", password)
    assert token
    a = app.users.context(uid)
    b = app.users.context(other)
    a.settings.update({"api_base": "https://example.invalid/v1", "api_model": "unused"})
    a = app.UserManager(app.DATA).context(uid)
    assert a.has_key and not b.has_key
    assert str(a.llm.client.base_url).rstrip("/") == config.DS_BASE_URL.rstrip("/")
    assert a.llm.model == config.DS_MODEL
    assert not app.get_api_settings(a)["ownKey"]

    def configure(ctx, **values):
        return loop.run_until_complete(app.set_api_settings(AsyncMock(json=AsyncMock(return_value=values)), ctx))

    url = "https://example.invalid/v1"
    assert configure(a, base=url).status_code == 400
    assert configure(a, model="unused").status_code == 400
    assert configure(b, base=url).status_code == 400
    own = secrets.token_hex(16)
    assert configure(b, base=url, key=own, model="local")["ownKey"]
    assert configure(b, base=url, model="updated")["ok"]
    assert configure(b, base=config.DS_BASE_URL).status_code == 400
    assert own not in json.dumps(app.get_api_settings(b))
    b = app.UserManager(app.DATA).context(other)
    assert b.llm.client.api_key == own and str(b.llm.client.base_url).rstrip("/") == url
    with patch.object(b.llm, "chat_simple", side_effect=RuntimeError(own)):
        assert own not in str(app.api_test(b))
    print("PASS API settings, restart and credential separation")
    mail = app._emailer
    with patch.object(mail, "EMAIL_AUTH_CODE", secrets.token_hex(12)):
        assert mail._smtp_config({"smtp_host": "example.invalid", "smtp_sender": "test@example.invalid"}) == (
            mail.SMTP_HOST, mail.SMTP_PORT, mail.EMAIL_SENDER, mail.EMAIL_AUTH_CODE)
        assert mail._smtp_config({"smtp_host": "example.invalid", "smtp_sender": "test@example.invalid",
                                  "smtp_auth_code": own})[-1] == own
    assert not app.notification_settings(a)["confirmed"]
    prefs = {k: {"app": True, "email": False} for k in app.delivery.KINDS}
    a.settings.set("notifications", prefs)
    app.users.context(uid).settings.set("notifications", prefs)
    with patch.object(app, "_push_news", return_value=False) as search, \
            patch.object(app.users, "context", side_effect=lambda i: a if i == uid else b):
        with patch.object(b, "has_key", False):
            for _ in range(4):
                app._run_push("news")
            assert search.call_count == 1
            with patch.object(app.time, "time", return_value=2e10):
                app._run_push("news")
            with patch.object(app.time, "time", return_value=3e10):
                app._run_push("news")
            with patch.object(app.time, "time", return_value=4e10):
                app._run_push("news")
            assert search.call_count == 3

    sensitive = secrets.token_hex(12)
    output = io.StringIO()
    with app.bind_user(a), contextlib.redirect_stdout(output), \
            patch.object(a.memory, "judge", return_value={}), \
            patch.object(a.memory, "apply", return_value={"action": "added", "content": sensitive}), \
            patch.object(app._core, "detect_todos", return_value={"has_todo": True, "todos": [{"title": sensitive}]}):
        a.agent._post_process("", "")
    assert sensitive not in output.getvalue()
    record = logging.LogRecord("uvicorn.access", 20, "", 0, "%s %s %s %s %s",
                               ("local", "GET", "/api/workspace/file?path=" + sensitive, "1.1", 200), None)
    app._AccessLogFilter().filter(record)
    assert sensitive not in record.getMessage()
    print("PASS private text and query parameters absent from logs")
    due = app.datetime.now().strftime("%Y-%m-%d %H:%M")
    app._add_todo(a, "concurrent", due)

    def complete(ctx, todo):
        with app.bind_user(ctx):
            app._toggle_todo(todo["id"], None, ctx)
        app._add_todo(ctx, "late", "")

    with patch.object(app, "_send_todo_reminder", side_effect=complete):
        app._run_todo_reminders()
    todos = app._user_todos(a)
    assert todos[-2]["done"] and todos[-1]["title"] == "late"
    print("PASS SMTP configuration, scheduled search limits and reminder write ordering")

    exercise_turns(app, root)
    exercise_reminders(app, loop, uid, other)
    exercise_memories(app, loop, uid, other, original_load)

    with app.bind_user(a):
        write = app._tools.tool_create_file
        write("稿件.md", "first")
        assert "稿件 (1).md" in write("稿件.md", "second")
        assert "稿件 (2).md" in write("稿件.md", "third", overwrite="true")
        assert app._tools.tool_read_file("稿件.md") == "first"
        write("稿件.md", "edited", overwrite=True)
        assert ".versions" not in app._tools.tool_list_files()
        expect_error(ValueError, app._tools.tool_list_files, ".versions")
    with app.bind_user(b):
        write("稿件.md", "other")
    original = a.workspace_dir / "稿件.md"
    ref = app.get_workspace_file("稿件.md", ctx=a)
    snapshot = ref["history"][0]["id"]
    assert not app.get_workspace_file("稿件.md", ctx=b)["history"]
    expect_error(app.HTTPException, app.get_workspace_version, "稿件.md", b.workspace_name,
                 app._file_version(b.workspace_dir / "稿件.md"), snapshot, b)
    request = dict(path="稿件.md", workspace=a.workspace_name, version=ref["version"],
                   action="restore", snapshot=snapshot)
    app._change_file("PATCH", request, a)
    assert original.read_text(encoding="utf8") == "first"
    expect_error(app.HTTPException, app._change_file, "PATCH", request, a)
    with app.bind_user(a):
        for i in range(12):
            write("稿件.md", str(i), overwrite=True)
    assert len(workspace.history(a.workspace_dir, original)) == workspace.MAX_VERSIONS
    with patch.object(storage.os, "replace", side_effect=OSError):
        expect_error(OSError, workspace.replace_with_history, a.workspace_dir, original, b"fail")
        expect_error(OSError, a.settings.set, "test", "fail")
    assert original.read_bytes() == b"11" and not a.settings.get("test")
    print("PASS collision, explicit update, bounded history, rollback, isolation and failed writes")

    (a.kb_dir / "notes.txt").write_bytes(b"knowledge")
    (a.uploads / "demo.jpg").write_bytes(b"sample")
    a.memory.memories = [{"id": 1, "content": "test"}]
    a.memory._save()
    a.sessions.save_messages([{"role": "user", "content": sensitive}])
    for name in ("custom-themes", "music"):
        (root / name).mkdir(exist_ok=True)
        (root / name / "fixture").write_bytes(b"sample")
    (root / "backend/.env").write_text(sensitive, encoding="utf-8")
    archive = root.parent / "archive"
    restored = root.parent / "restored"
    backup.transfer(root, archive)
    assert not (archive / "payload/backend/.env").exists()
    assert not backup._accounts(archive / "payload")["tokens"]
    assert app.users.uid_for_token(token) == uid
    assert backup.verify(archive)
    expect_error(FileExistsError, backup.transfer, archive, root, restore=True)
    backup.transfer(archive, restored, restore=True)
    accounts = app.UserManager(restored / "backend/data")
    assert not accounts.uid_for_token(token) and accounts.verify_password(uid, password)
    after = accounts.context(uid)
    assert after.sessions.get_messages()[0]["content"] == sensitive
    assert after.memory.memories[0]["content"] == "test"
    assert (after.workspace_dir / "稿件.md").read_bytes() == b"11"
    assert len(workspace.history(after.workspace_dir, after.workspace_dir / "稿件.md")) == 10
    assert accounts.context(other).own_key == own
    assert (after.kb_dir / "notes.txt").read_bytes() == b"knowledge"
    assert (after.uploads / "demo.jpg").read_bytes() == b"sample"
    (archive / "payload/music/fixture").write_bytes(b"damaged")
    expect_error(ValueError, backup.transfer, archive, root.parent / "rejected", restore=True)
    assert not (root.parent / "rejected").exists()
    accounts.auth_file.write_bytes(b"{")
    expect_error(ValueError, app.UserManager, accounts.data_dir)
    assert accounts.auth_file.read_bytes() == b"{"
    print("PASS offline backup, clean restore, invalidated tokens and corrupt data rejection")


def exercise_turns(app, root):
    from concurrent.futures import ThreadPoolExecutor
    import threading
    from agent import jobs, runtime, storage

    folder = root / "isolated"
    users = app.UserManager(folder)
    contexts = []
    for name in ("alpha", "beta"):
        uid, error = users.register(name, secrets.token_hex(12))
        assert not error
        ctx = users.context(uid)
        ctx.has_key = True
        ctx.memory.apply({"action": "create", "content": name})
        contexts.append(ctx)
    a, b = contexts
    gate = threading.Barrier(2)

    def send(ctx):
        def stream(rows, tools):
            if rows[-1]["role"] == "user":
                assert ctx.username in rows[0]["content"]
                gate.wait(timeout=10)
                for idx, (tool, args) in enumerate([
                        ("todo_add", {"title": ctx.username}),
                        ("create_file", {"path": "common.txt", "content": ctx.username})]):
                    yield {"type": "tool_delta", "id": str(idx), "index": idx, "name": tool,
                           "arguments": json.dumps(args)}
            else:
                assert rows[-1]["role"] == "tool"
                yield {"type": "text", "content": "reply"}
        frames = []
        with runtime.user_scope(ctx), patch.object(ctx.llm, "stream", stream):
            app._stream_turn(ctx, "test", threading.Event(), frames.append, app.time.monotonic(), None, None)
        assert frames[-1]["type"] == "done"
        assert frames[-1]["messageId"] == app.get_session(ctx=ctx)["messages"][-1]["id"]
        assert (ctx.workspace_dir / "common.txt").read_text("utf8") == ctx.username
        assert [row["title"] for row in app.get_todos(ctx)["items"]] == [ctx.username]

    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(send, contexts))
    assert not runtime.current_user.get()
    print("PASS concurrent tool calls, isolated prompts, workspace, tasks and matching saved IDs")

    def reload_account():
        ctx = app.UserManager(folder).context(a.uid)
        ctx.has_key = True
        return ctx

    def fake(prompt, **kwargs):
        if "记忆管理" in prompt:
            return json.dumps({"action": "create", "content": "record"})
        return json.dumps({"has_todo": True, "todos": [{"title": "明天归还", "due": "2030-01-02 12:00"}]})

    def crash_after_stage(ctx, sid, job, **changes):
        if changes.get("memory", 0) is None:
            raise OSError("injected interruption")
        return original(ctx, sid, job, **changes)

    restored = reload_account()
    original = jobs._replace
    with patch.object(restored.llm, "chat_simple", side_effect=fake), patch.object(jobs, "_replace", crash_after_stage):
        expect_error(OSError, jobs.drain, restored, app._norm_todo_title)
    restored = reload_account()
    with patch.object(restored.llm, "chat_simple", side_effect=fake) as client:
        jobs.drain(restored, app._norm_todo_title)
        jobs.drain(restored, app._norm_todo_title)
        assert client.call_count == 1
    restored = reload_account()
    assert [m["content"] for m in restored.memory.memories] == ["alpha", "record"]
    assert [m["title"] for m in app._user_todos(restored)] == ["alpha", "归还"]
    assert app._user_todos(restored)[-1]["due"] == "2030-01-02 12:00"
    assert not restored.sessions.get().get("pending")
    assert b.sessions.get().get("pending")
    b.settings.set("memory_epoch", "cleared")
    b.memory.clear()
    with patch.object(b.llm, "chat_simple", side_effect=fake) as client:
        jobs.drain(b, app._norm_todo_title)
        assert not b.memory.memories and client.call_count == 1
    print("PASS crash recovery, deduplicated extraction, clear boundary, normalized date and job isolation")

    before = app.get_session(ctx=restored)
    events = []
    with patch.object(restored.llm, "stream", return_value=iter([{"type": "text", "content": "unsaved"}])), \
            patch.object(restored.sessions, "commit", side_effect=OSError("full")), runtime.user_scope(restored):
        expect_error(OSError, app._stream_turn, restored, "test", threading.Event(), events.append,
                     app.time.monotonic(), None, None)
    assert not any(e["type"] == "done" for e in events)
    assert before == app.get_session(ctx=restored) == app.get_session(ctx=reload_account())
    signal = threading.Event()

    def stop_after_tool(event):
        if event["type"] == "tool_result":
            signal.set()

    tool = {"type": "tool_delta", "id": "stop", "index": 0, "name": "todo_add",
            "arguments": json.dumps({"title": "survives"})}
    with patch.object(restored.llm, "stream", return_value=iter([tool])), runtime.user_scope(restored):
        app._stream_turn(restored, "interrupt", signal, stop_after_tool, app.time.monotonic(), None, None)
    assert "survives" in app.get_session(ctx=reload_account())["messages"][-1]["text"]
    assert "survives" not in json.dumps(runtime.snapshot())
    print("PASS failed commit has no done, stopped tool receipt survives restart, anonymous timing")

    rows = [{"role": "system", "content": "system"}, {"role": "user", "content": "ancient" * 10000},
            {"role": "user", "content": "recent"}, {"role": "assistant", "tool_calls": [{"id": "id1"}]},
            {"role": "tool", "tool_call_id": "id1", "content": "x" * 20000}]
    restored.agent.messages = rows
    selected = restored.agent._model_input()
    assert len(selected) == 4 and selected[1]["content"] == "recent"
    assert len(selected[-1]["content"]) < 8200 and len(rows[-1]["content"]) == 20000
    busy = PermissionError("transient")
    busy.winerror = 32
    real = storage.os.replace
    attempts = []

    def replace(src, dst):
        attempts.append(dst)
        if len(attempts) == 1:
            raise busy
        return real(src, dst)

    with patch.object(storage.os, "replace", side_effect=replace):
        storage.save_json(folder / "sample.json", {})
    assert len(attempts) == 2
    print("PASS context budget and transient Windows sharing conflict")

    sid = restored.sessions.active_id
    rows = restored.sessions.get_messages() + [{"role": "user", "content": "sample"},
                                                {"role": "assistant", "content": "answer"}]
    jobs.commit_reply(restored, sid, rows, len(rows)-2, None, None)
    calls = []

    def fail_memory(prompt, **kwargs):
        if "记忆管理" in prompt:
            calls.append("memory")
            raise TimeoutError
        calls.append("todo")
        return '{"has_todo":false}'

    start = app.time.time()
    with patch.object(restored.llm, "chat_simple", side_effect=fail_memory):
        for tick in (0, 1, 35, 100, 200):
            with patch.object(app.time, "time", return_value=start + tick):
                jobs.drain(restored, app._norm_todo_title)
    assert calls == ["memory", "todo", "memory", "memory"] and not restored.sessions.get()["pending"]
    print("PASS bounded retries, failed memory does not delay todo detection")


def exercise_memories(app, loop, uid, other, original_load):
    import numpy as np
    a = app.users.context(uid)
    b = app.users.context(other)

    def submit(path="/api/memory", **body):
        req = AsyncMock(json=AsyncMock(return_value=body))
        req.url.path = path
        return loop.run_until_complete(app.post_memory(req, a))["item"]

    old = app._bind_globals(a)
    try:
        m = submit(value="用户喜欢喝咖啡")
        assert "咖啡" in a.memory.get_summary()
        a.memory.apply({"action": "create", "content": "用户喜欢喝绿茶"})
        a.memory.apply({"action": "create", "content": "用户喜欢喝红茶"})
        assert len(app.get_memory(a)["items"]) == len(app.old_memory.memories) == 3
        edited = submit(**dict(m, value="用户只喝白水"))
        expect_error(app.HTTPException, submit, **m)
        assert a.memory.apply({"action": "update", "target_id": a.memory.memories[-1]["id"],
                               "content": "用户喝果汁"})["action"] == "skipped"
        assert not a.kb.search("咖啡") and a.kb.search("白水") and not b.kb.search("白水")
        req = AsyncMock(json=AsyncMock(return_value=edited))
        req.url.path = "/api/memory/delete"
        loop.run_until_complete(app.post_memory(req, a))
        assert not a.kb.search("白水") and len(a.memory.memories) == 2
        auto = a.memory.memories[0]["id"]
        with patch.object(app._memory.llm, "chat_simple", return_value=json.dumps(
                {"action": "update", "target_id": str(auto), "content": "喜欢花茶"})):
            assert a.memory.apply(a.memory.judge("test", ""))["action"] == "updated"
        assert not a.kb.search("绿茶") and a.kb.search("花茶")
        (a.kb_dir / "memory.txt").write_text("旧索引咖啡", encoding="utf8")
        (a.kb_dir / "independent.txt").write_text("单独笔记", encoding="utf8")
        assert not app.legacy_preview(a)["items"][0]["active"]
        sid = app._ensure_day_session(a, app._today())
        a.sessions.save_messages([{"role": "user", "content": "咖啡"}], sid)
        app.old_sessions.sessions = a.sessions.sessions
        revision = a.memory.revision
        app.clear_memory(a)
        assert not app._understanding_materials()[1]
        assert a.memory.apply({"action": "create", "content": "旧任务"}, revision)["action"] == "stale"
        assert not a.memory.memories and not a.kb.search("花茶")
    finally:
        app._unbind_globals(old, a)
    restored = app.UserManager(app.DATA).context(uid)
    with patch.object(restored.kb, "_embed", return_value=(np.zeros((1, 1)), False)):
        original_load(restored.kb)
    assert restored.kb.search("单独笔记") and not restored.kb.search("咖啡")
    assert not restored.memory.memories and restored.sessions.get_messages(sid)
    assert restored.settings.get("memory_cutoffs")[sid] == 1
    print("PASS memory identity, corrections, stale jobs, clear, isolated documents and restart")


def exercise_reminders(app, loop, uid, other):
    a = app.users.context(uid)
    b = app.users.context(other)
    assert not app.notification_settings(b)["confirmed"]
    prefs = app.delivery.preferences(a)
    prefs["todo"]["email"] = True
    prefs["news"]["app"] = False
    req = AsyncMock(json=AsyncMock(return_value=prefs))
    loop.run_until_complete(app.save_notifications(req, a))
    assert app.UserManager(app.DATA).context(uid).settings.get("notifications") == prefs
    with patch.object(app, "_push_news") as news:
        app._run_push("news", force=True)
        news.assert_not_called()
    due = app.datetime.now().strftime("%Y-%m-%d %H:%M")
    todo = app._add_todo(a, "delivery", due)["item"]
    with patch.object(app._emailer, "deliver_email", side_effect=["failed", "accepted"]) as send:
        app._run_todo_reminders()
        app._run_todo_reminders()
        assert send.call_count == 1 and len(a.inbox.items) == 1
        assert not app._user_todos(a)[-1].get("reminded_at")
        state = app.get_notifications(a)["history"][0]
        assert state["email"] == "failed" and state["app"] == "sent"
        with patch.object(app.time, "time", return_value=app.time.time() + 301):
            app._run_todo_reminders()
        assert send.call_count == 2 and app._user_todos(a)[-1]["reminded_at"]
    assert not b.inbox.items and len(a.inbox.items) == 1
    app.read_notifications(a)
    assert not app.get_notifications(a)["unread"]
    future = (app.datetime.now() + app.timedelta(days=1)).strftime("%Y-%m-%d %H:%M")
    change = AsyncMock(json=AsyncMock(return_value={"id": todo["id"], "previous": due, "due": future}))
    assert not loop.run_until_complete(app.reschedule(change, a))["item"].get("reminded_at")
    with patch.object(app._emailer, "deliver_email", return_value="unknown") as send:
        app._add_todo(a, "ambiguous", due)
        app._run_todo_reminders()
        app._run_todo_reminders()
        assert send.call_count == 1 and app.get_notifications(a)["history"][0]["email"] == "unknown"
    st = dict(email="a@example.invalid", smtp_sender="b@example.invalid", smtp_host="example.invalid",
              smtp_auth_code="fake")
    with patch.object(app._emailer.smtplib, "SMTP_SSL") as smtp:
        client = smtp.return_value.__enter__.return_value
        client.login.side_effect = TimeoutError
        assert app._emailer.deliver_email("test", "", st) == "failed"
        client.login.side_effect = None
        client.sendmail.side_effect = TimeoutError
        assert app._emailer.deliver_email("test", "", st) == "unknown"
        client.sendmail.side_effect = None
        client.sendmail.return_value = {}
        smtp.return_value.__exit__.side_effect = TimeoutError
        assert app._emailer.deliver_email("test", "", st) == "accepted"
    prefs["news"]["email"] = True
    a.settings.set("notifications", prefs)
    count = len(a.inbox.items)
    with patch.object(app._emailer, "deliver_email", return_value="failed") as send:
        start = app.time.time()
        app.delivery.deliver(a, "news", "news", "digest")
        for seconds in (30, 305, 910, 1800, 3600):
            with patch.object(app.time, "time", return_value=start + seconds):
                app.delivery.retry_daily(a)
        assert send.call_count == 3 and len(a.inbox.items) == count
    with patch.object(app._emailer, "deliver_email") as send:
        app.delivery.deliver(a, "news", "news", "digest", revision=a.memory.revision - 1)
        send.assert_not_called()
    print("PASS account channels, inbox, mail failure, safe retry, ambiguous result and rescheduling")


def main():
    if not __debug__:
        raise RuntimeError("请关闭 Python 优化模式再运行测试")
    for key in list(os.environ):
        if key.startswith(("OPENAI_", "DEEPSEEK_", "XIAOLI_", "TAVILY_", "SMTP_", "EMBED_", "DS_")):
            del os.environ[key]
    source = Path(__file__).resolve().parent
    with TemporaryDirectory(dir=Path.cwd()) as temp:
        root = Path(temp).resolve() / "project"
        dest = root / "backend"
        (dest / "agent").mkdir(parents=True)
        for path in [source / n for n in ("main.py", "backup.py", "multiuser.py")] + list((source / "agent").glob("*.py")):
            shutil.copyfile(path, dest / path.relative_to(source))
        sys.path.insert(0, str(dest))
        with contextlib.closing(asyncio.new_event_loop()) as loop:
            with patch("socket.socket.connect", side_effect=RuntimeError("offline")):
                exercise(root, loop)


if __name__ == "__main__":
    main()
