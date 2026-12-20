"""
收件箱模块 —— 推送内容的站内存储（对齐老师范式）

主动服务（定时推送 / 关键词监控 / 待办提醒）产出的内容，都先塞进这个"收件箱"，
前端侧栏轮询展示，不打断聊天。相当于助手给你留的"便签盒"。

和旧版 notify.py 的区别：这里只负责"存/取通知"，不再碰调度、推送、监控。
一个模块只做一件事。
"""

import json
from .storage import save_json
import os
from datetime import datetime

from .config import DATA_DIR, NOTIFY_FILE


class Inbox:
    """收件箱：存通知、读通知、标已读、清空"""

    def __init__(self, filepath: str = NOTIFY_FILE):
        self.filepath = filepath
        self.items: list[dict] = []
        self._load()

    def _load(self):
        os.makedirs(DATA_DIR, exist_ok=True)
        if os.path.exists(self.filepath):
            with open(self.filepath, "r", encoding="utf-8") as f:
                self.items = json.load(f)

    def _save(self):
        os.makedirs(DATA_DIR, exist_ok=True)
        save_json(self.filepath, self.items)

    def push(self, ntype: str, title: str, body: str, data: dict = None) -> dict:
        """添加一条通知。

        data 是可选的结构化附加数据（如资讯的"一条条"链接列表），
        前端据它渲染成可点击、可折叠的条目；没有就不带这个字段。
        """
        next_id = max((i["id"] for i in self.items), default=0) + 1
        item = {
            "id": next_id,
            "type": ntype,               # news / todo / watch / encourage / weather
            "title": title,
            "body": body,
            "time": datetime.now().strftime("%m-%d %H:%M"),
            "read": False,
        }
        if data is not None:
            item["data"] = data
        candidate = self.items[-49:] + [item]
        save_json(self.filepath, candidate)
        self.items = candidate
        return item

    def all(self) -> list[dict]:
        """按时间倒序返回（最新的在最上面）"""
        return list(reversed(self.items))

    def unread(self) -> int:
        return sum(1 for i in self.items if not i["read"])

    def mark_all_read(self):
        candidate = [dict(i, read=True) for i in self.items]
        save_json(self.filepath, candidate)
        self.items = candidate

    def clear(self):
        self.items = []
        self._save()


# 全局实例（整个程序共用一个收件箱）
inbox = Inbox()
