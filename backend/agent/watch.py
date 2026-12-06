"""
主动监控模块 —— 关键词监控 + 待办提醒（对齐老师范式）

之前的 notify.py 把"调度 / 推送 / 监控"全塞一个类里，这里拆成两块：
    - scheduler.py：固定时间点触发（14:00 资讯 / 21:30 鼓励）
    - watch.py：    间隔轮询（关键词监控 + 待办到期提醒）

本模块一个后台守护线程，每隔 PROACTIVE_INTERVAL 秒醒来检查：
    1. 关键词监控：用户说"帮我盯着 XX"，就定时搜，出现新标题才推
    2. 待办提醒：  有今天/明天到期的待办，提前提醒（不重复轰炸）

关键点：用一个 state 文件记录"已经做过了"的进度，防止重复推送——
    - 某条待办已经提醒过了 → 不再提醒
    - 某个监控词已经看过哪些标题 → 只有"新标题"才推
"""

import json
import os
import threading
import time
from datetime import datetime, date

from .config import (
    DATA_DIR, WATCH_FILE, WATCH_STATE_FILE,
    PROACTIVE_INTERVAL, REMIND_AHEAD_DAYS,
)
from .inbox import inbox


# ============================================================
# 监控关键词列表：增/删/查
# ============================================================
class WatchList:
    """用户说"帮我盯着 XX"，就把 XX 记进这个列表"""

    def __init__(self, filepath: str = WATCH_FILE):
        self.filepath = filepath
        self.keywords: list[str] = []
        self._load()

    def _load(self):
        os.makedirs(DATA_DIR, exist_ok=True)
        if os.path.exists(self.filepath):
            with open(self.filepath, "r", encoding="utf-8") as f:
                self.keywords = json.load(f)

    def _save(self):
        os.makedirs(DATA_DIR, exist_ok=True)
        with open(self.filepath, "w", encoding="utf-8") as f:
            json.dump(self.keywords, f, ensure_ascii=False, indent=2)

    def all(self) -> list[str]:
        return self.keywords

    def add(self, keyword: str) -> str:
        keyword = (keyword or "").strip()
        if not keyword:
            return "监控关键词不能为空"
        if keyword in self.keywords:
            return f"已经在监控「{keyword}」了"
        self.keywords.append(keyword)
        self._save()
        return f"✅ 已开始监控「{keyword}」，有新消息会推送到通知中心"

    def remove(self, keyword: str) -> str:
        keyword = (keyword or "").strip()
        if keyword in self.keywords:
            self.keywords.remove(keyword)
            self._save()
            return f"已取消监控「{keyword}」"
        return f"没有在监控「{keyword}」"


# ============================================================
# 主动监控：后台线程，定时跑关键词监控 + 待办提醒
# ============================================================
class WatchMonitor:
    """间隔轮询的后台监控器"""

    def __init__(self, interval: int = PROACTIVE_INTERVAL):
        self.interval = interval
        self._state: dict = {}
        self._load_state()
        self._thread = None

    # ── state 文件：记录"已经做过了"的进度，防止重复推送 ──
    def _load_state(self):
        os.makedirs(DATA_DIR, exist_ok=True)
        if os.path.exists(WATCH_STATE_FILE):
            with open(WATCH_STATE_FILE, "r", encoding="utf-8") as f:
                self._state = json.load(f)

    def _save_state(self):
        os.makedirs(DATA_DIR, exist_ok=True)
        with open(WATCH_STATE_FILE, "w", encoding="utf-8") as f:
            json.dump(self._state, f, ensure_ascii=False, indent=2)

    # ── 启动 ──
    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._thread = threading.Thread(target=self._run, daemon=True, name="watch-monitor")
        self._thread.start()
        print(f"🔭 主动监控已启动（关键词监控 / 待办提醒，每 {self.interval}s 检查一次）")

    def _run(self):
        while True:
            for fn in (self._check_todos, self._check_keywords):
                try:
                    fn()
                except Exception as e:
                    print(f"⚠️ 主动监控 {fn.__name__} 失败：{e}")
            self._save_state()
            time.sleep(self.interval)

    # ── 检查 1：待办提醒 ──
    def _check_todos(self):
        from .tools import _load_todos
        today = date.today()
        reminded = self._state.setdefault("reminded", {})
        for t in _load_todos():
            if t.get("done"):
                continue
            due = (t.get("due") or "").strip()[:10]
            if not due:
                continue
            try:
                d = datetime.strptime(due, "%Y-%m-%d").date()
            except ValueError:
                continue
            days_left = (d - today).days
            # 只提醒"未来 REMIND_AHEAD_DAYS 天内到期"或"已经过期"的
            if days_left > REMIND_AHEAD_DAYS:
                continue
            key = f"{t['title']}:{due}"
            if key in reminded:
                continue
            if days_left < 0:
                msg = f"待办「{t['title']}」已过期 {abs(days_left)} 天，记得处理哦"
            elif days_left == 0:
                msg = f"待办「{t['title']}」今天截止！"
            else:
                msg = f"待办「{t['title']}」明天截止！"
            inbox.push("todo", "待办提醒", msg)
            reminded[key] = True

    # ── 检查 2：关键词监控 ──
    def _check_keywords(self):
        from .tools import _search_tavily
        seen_map = self._state.setdefault("watch_seen", {})
        for kw in watch.all():
            results = _search_tavily(kw, max_results=3)
            if not results:
                continue
            titles = [r.get("title", "无标题") for r in results]

            # 第一次监控这个词：只建立"基线"，不推送（否则一上来就刷屏）
            if kw not in seen_map:
                seen_map[kw] = titles[-20:]
                continue

            seen = set(seen_map[kw])
            new_results = [r for r in results if r.get("title", "无标题") not in seen]
            if new_results:
                items = [
                    {
                        "title": r.get("title", "无标题"),
                        "url": r.get("url", ""),
                        "snippet": (r.get("content", "") or "")[:150],
                    }
                    for r in new_results
                ]
                inbox.push("watch", f"监控「{kw}」有新消息", f"发现 {len(new_results)} 条", data={"items": items})
                seen_map[kw] = list(seen.union(titles))[-20:]


# 全局实例（整个程序共用）
watch = WatchList()
watch_monitor = WatchMonitor()
