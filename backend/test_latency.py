"""断网模拟模型，实际通过回环 HTTP 和 SSE 测量。python -B backend/test_latency.py"""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import shutil
import socket
import sys
import tempfile
import threading
import time
from unittest.mock import patch

import requests
import uvicorn


def exercise(m):
    accounts = {}
    for key in "AB":
        uid, err = m.users.register("sample" + key, os.urandom(24).hex())
        assert not err
        ctx = accounts[key] = m.users.context(uid)
        ctx.has_key = True
        m._add_todo(ctx, key, "")
    m.users.context_for_token = accounts.get
    a = accounts["A"]
    started = threading.Event()

    def stream(*args, **kwargs):
        started.set()
        yield {"type": "text", "content": "testing"}
        time.sleep(10)
        yield {"type": "text", "content": " completed"}

    a.llm.stream = stream
    a.llm.chat_simple = lambda *args, **kwargs: '{"action":"skip","has_todo":false}'
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    url = "http://127.0.0.1:%d/api/" % sock.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(m.app, lifespan="off", log_level="error"))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()

    def session(key):
        s = requests.Session()
        s.trust_env = False
        s.cookies.set("xl_auth", key)
        return s

    def chat():
        with session("A") as s, s.post(url + "chat", json={"text": "sample"}, stream=True, timeout=30) as r:
            r.raise_for_status()
            for line in r.iter_lines(chunk_size=1):
                if not line.startswith(b"data: "):
                    continue
                ev = json.loads(line[6:])
                if ev["type"] == "done":
                    store = json.loads(Path(a.sessions_file).read_text("utf8"))
                    rows = store["sessions"][store["active_id"]]["messages"]
                    messages = m._visible_messages(rows)
                    return bool(messages and messages[-1]["text"] == "testing completed"
                                and messages[-1]["id"] == ev["messageId"])
            raise AssertionError("missing done")

    def probe():
        with session("B") as s:
            begin = time.perf_counter()
            res = s.get(url + "todos", timeout=25)
            elapsed = (time.perf_counter() - begin) * 1000
            return elapsed, res.json()["items"][0]["title"] == "B"

    try:
        for _ in range(120):
            if server.started:
                break
            time.sleep(0.05)
        assert server.started
        assert probe()[1]
        with ThreadPoolExecutor(max_workers=13) as pool:
            result = pool.submit(chat)
            assert started.wait(10)
            futures = []
            for _ in range(100):
                futures.append(pool.submit(probe))
                time.sleep(.085)
            results = [f.result() for f in futures]
            print("wrong account:", sum(not match for _, match in results))
            times = sorted(elapsed for elapsed, _ in results)
            saved = result.result()
        print("B reads=100, A stream=10s, p50=%.1fms p95=%.1fms max=%.1fms saved_at_done=%s" %
              (times[49], times[94], times[-1], saved))
        for _ in range(100):
            if not a.jobs_lock.locked() and not a.sessions.get().get("pending"):
                break
            time.sleep(.05)
        assert not a.sessions.get().get("pending"), "post-processing incomplete"
        assert saved and times[94] < 300 and all(match for _, match in results)
        first = threading.Event()
        release = threading.Event()
        order = []

        def next_reply(rows, tools):
            prompt = rows[-1]["content"]
            order.append(prompt)
            if prompt == "one":
                first.set()
                assert release.wait(6)
            if prompt == "two":
                assert rows[-2]["content"] == "saved one"
            yield {"type": "text", "content": "saved " + prompt}

        def post(text):
            with session("A") as s:
                res = s.post(url + "chat", json={"text": text}, timeout=12)
                res.raise_for_status()
                return [json.loads(line[6:]) for line in res.iter_lines() if line.startswith(b"data: ")]

        a.llm.stream = next_reply
        with ThreadPoolExecutor(max_workers=2) as pool:
            one = pool.submit(post, "one")
            assert first.wait(5)
            two = pool.submit(post, "two")
            time.sleep(.15)
            assert order == ["one"]
            release.set()
            assert all(f.result()[-1]["type"] == "done" for f in (one, two))
        assert order == ["one", "two"]
        with session("A") as s:
            rows = s.get(url + "session", timeout=10).json()["messages"]
            assert [r["text"] for r in rows[-4:]] == ["one", "saved one", "two", "saved two"]
        for _ in range(100):
            if not a.jobs_lock.locked() and not a.sessions.get().get("pending"):
                break
            time.sleep(.05)
        assert not a.sessions.get().get("pending")
        print("PASS same-account turn order and immediate history")
    finally:
        server.should_exit = True
        thread.join(5)


def main():
    for key in list(os.environ):
        if key.startswith(("OPENAI_", "DEEPSEEK_", "XIAOLI_", "TAVILY_", "SMTP_", "EMBED_", "DS_")):
            del os.environ[key]
    source = Path(__file__).resolve().parent
    with tempfile.TemporaryDirectory(dir=Path.cwd()) as temp:
        dest = Path(temp) / "project/backend"
        (dest / "agent").mkdir(parents=True)
        for p in [source / "main.py", source / "multiuser.py", *(source / "agent").glob("*.py")]:
            shutil.copyfile(p, dest / p.relative_to(source))
        sys.path.insert(0, str(dest))
        import main as m
        assert m.DATA == dest.resolve() / "data"
        with patch("agent.rag.RAGKnowledge._embed", side_effect=AssertionError("unexpected embedding")):
            exercise(m)


if __name__ == "__main__":
    main()
