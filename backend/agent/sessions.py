from __future__ import annotations
"""
会话管理模块 —— 多会话持久化（阶段3）

之前的助手只有一个"全局历史"：点"新会话"就把历史清空，旧的找不回来。
这个模块让它像 ChatGPT 一样：能新建多个对话、随时切换、删掉不要的，
而且全都写进 data/sessions.json，重启服务也不丢。

每个会话是一个 dict：
    {
        "id": "一串短 id",
        "title": "对话标题（默认'新对话'，第一条消息后自动改成消息前20字）",
        "messages": [ {"role": "system", ...}, {"role": "user", ...}, ... ],
        "created_at": "...",
        "updated_at": "...",
    }

messages 存的就是 OpenAI 格式的消息列表（含 system 提示词、工具调用等），
这样切会话时直接整套塞回 agent，历史就完整恢复了。
"""

import json
from .storage import save_json, storage_lock
import os
import uuid
from datetime import datetime

from .config import DATA_DIR, SESSIONS_FILE


def _new_id() -> str:
    """生成一个短的、不会撞车的会话 id"""
    return uuid.uuid4().hex[:12]


class SessionStore:
    """会话仓库：增/删/改/查 + 记录"当前激活的是哪个" """

    def __init__(self, filepath: str = SESSIONS_FILE):
        self.filepath = filepath
        self.sessions: dict[str, dict] = {}   # id -> session dict
        self.active_id: str | None = None
        self._load()

    # ── 存与取（硬盘读写）──
    def _load(self):
        os.makedirs(DATA_DIR, exist_ok=True)
        if os.path.exists(self.filepath):
            with open(self.filepath, "r", encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data, dict) or not isinstance(data.get("sessions"), dict):
                raise ValueError("会话文件格式异常，已保留原件")
            self.sessions = data["sessions"]
            self.active_id = data.get("active_id")

        # 首次启动：自动建一个默认会话，别让用户面对空屏
        if not self.sessions:
            self.create("新对话")
        # 保证 active_id 指向一个真实存在的会话（文件可能被手动改坏）
        if self.active_id not in self.sessions:
            self.active_id = self._latest_id()

    def _save(self):
        os.makedirs(DATA_DIR, exist_ok=True)
        save_json(self.filepath, {"sessions": self.sessions, "active_id": self.active_id})

    def commit(self, sid, **changes):
        """用同一个原子替换发布消息与任务，失败时内存仍指向上次成功的版本。"""
        with storage_lock:
            updated = {**self.sessions[sid], **changes}
            save_json(self.filepath, {"sessions": {**self.sessions, sid: updated},
                                      "active_id": self.active_id})
            self.sessions[sid] = updated

    def _latest_id(self) -> str | None:
        """按更新时间倒序，返回最近动过的那个会话 id"""
        if not self.sessions:
            return None
        return max(self.sessions, key=lambda k: self.sessions[k].get("updated_at", ""))

    # ── 增 ──
    def create(self, title: str = "新对话") -> dict:
        sid = _new_id()
        now = datetime.now().isoformat()[:19]
        self.sessions[sid] = {
            "id": sid,
            "title": title,
            "messages": [],
            "created_at": now,
            "updated_at": now,
        }
        self.active_id = sid
        self._save()
        return self.sessions[sid]

    # ── 查 ──
    def list(self) -> list[dict]:
        """返回会话元信息（不含完整 messages），按更新时间倒序，最新的在前"""
        items = []
        for sid, s in self.sessions.items():
            msgs = s.get("messages", [])
            # 只数"真实对话"条数（跳过 system 提示词）
            n = sum(1 for m in msgs if m.get("role") in ("user", "assistant"))
            items.append({
                "id": sid,
                "title": s.get("title", "新对话"),
                "message_count": n,
                "created_at": s.get("created_at", ""),
                "updated_at": s.get("updated_at", ""),
            })
        return sorted(items, key=lambda x: x["updated_at"], reverse=True)

    def get(self, sid: str | None = None) -> dict | None:
        sid = sid or self.active_id
        return self.sessions.get(sid)

    def get_messages(self, sid: str | None = None) -> list[dict]:
        s = self.get(sid)
        return s.get("messages", []) if s else []

    # ── 改 ──
    def save_messages(self, messages: list[dict], sid: str | None = None):
        """对话结束后，把最新的消息历史存回当前会话"""
        sid = sid or self.active_id
        if sid not in self.sessions:
            return
        self.sessions[sid]["messages"] = messages
        self.sessions[sid]["updated_at"] = datetime.now().isoformat()[:19]
        self._save()

    def touch_title(self, title: str, sid: str | None = None):
        """把会话标题改成用户第一条消息的前面一段（只在还是'新对话'时）"""
        sid = sid or self.active_id
        if sid in self.sessions and self.sessions[sid].get("title") == "新对话":
            self.sessions[sid]["title"] = title
            self._save()

    def switch(self, sid: str) -> dict | None:
        """切到某个会话，返回它的完整数据；不存在返回 None"""
        if sid not in self.sessions:
            return None
        self.active_id = sid
        self._save()
        return self.sessions[sid]

    # ── 删 ──
    def delete(self, sid: str) -> bool:
        if sid not in self.sessions:
            return False
        del self.sessions[sid]
        # 删的是当前会话 → 自动切到最近动过的那个；全删光了就新建一个
        if self.active_id == sid:
            self.active_id = self._latest_id()
            if self.active_id is None:
                self.create("新对话")
        self._save()
        return True


# 全局实例（整个程序共用一个会话仓库）
sessions = SessionStore()
