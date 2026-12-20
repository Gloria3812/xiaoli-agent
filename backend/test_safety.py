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
            app._toggle_todo(todo["id"])
        app._add_todo(ctx, "late", "")

    with patch.object(app, "_send_todo_reminder", side_effect=complete):
        app._run_todo_reminders()
    todos = app._user_todos(a)
    assert todos[-2]["done"] and todos[-1]["title"] == "late"
    print("PASS SMTP configuration, scheduled search limits and reminder write ordering")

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
