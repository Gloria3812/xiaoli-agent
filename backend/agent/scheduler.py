"""
定时调度模块 —— 到点执行推送任务（对齐老师范式）

之前的 notify.py 把"调度"和"推送内容"揉在一起，这个模块把它们拆开：
    - scheduler.py：只管"什么时候到点、到点叫谁干活"（通用调度器）
    - pusher.py：   只管"具体推送什么内容"（资讯摘要 / 鼓励语）

调度器本身不含任何业务逻辑，像闹钟一样：你往里面注册几个
"几时几分 → 调哪个函数"，它到点就帮你触发一次，按日期去重
（同一个任务一天只触发一次，重启服务也不会当天重复推）。
"""

import json
import os
import threading
from datetime import datetime

from .config import DATA_DIR, SCHEDULER_FILE


class Scheduler:
    """每天在指定 (时, 分) 执行一次任务的通用调度器"""

    def __init__(self):
        self.tasks: list[tuple] = []   # [(hour, minute, name, func)]
        self.last_run: dict = {}       # {name: "2026-08-17 14:00:03"}
        self._stop = threading.Event()
        self._load_state()

    # ── 注册任务 ──
    def register(self, hour: int, minute: int, name: str, func):
        self.tasks.append((hour, minute, name, func))

    # ── 状态持久化（重启后当天不重复触发）──
    def _load_state(self):
        try:
            with open(SCHEDULER_FILE, "r", encoding="utf-8") as f:
                self.last_run = json.load(f)
        except Exception:
            self.last_run = {}

    def _save_state(self):
        os.makedirs(DATA_DIR, exist_ok=True)
        with open(SCHEDULER_FILE, "w", encoding="utf-8") as f:
            json.dump(self.last_run, f, ensure_ascii=False, indent=2)

    # ── 启动主循环 ──
    def start(self):
        t = threading.Thread(target=self._loop, daemon=True, name="scheduler")
        t.start()
        desc = ", ".join(f"{h:02d}:{m:02d} {n}" for h, m, n, _ in self.tasks)
        print(f"⏰ 定时调度已启动 → {desc}")

    def _loop(self):
        while not self._stop.is_set():
            now = datetime.now()
            today = now.date().isoformat()
            for hour, minute, name, func in self.tasks:
                # 到点 + 今天还没跑过 → 触发
                if (now.hour == hour and now.minute == minute
                        and self.last_run.get(name, "").split(" ")[0] != today):
                    self.last_run[name] = now.isoformat()[:19]
                    self._save_state()
                    print(f"⏰ [{now.strftime('%H:%M')}] 触发定时任务：{name}")
                    try:
                        func()
                    except Exception as e:
                        print(f"⏰ 任务 {name} 执行失败：{e}")
            self._stop.wait(20)

    # ── 状态查询（前端展示用）──
    def status(self) -> dict:
        return {
            "tasks": [
                {
                    "name": name,
                    "time": f"{hour:02d}:{minute:02d}",
                    "last_run": self.last_run.get(name),
                }
                for hour, minute, name, _ in self.tasks
            ]
        }
