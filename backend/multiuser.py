"""
多用户基础层（第一阶段）

职责：
- 账号：注册 / 登录 / 登出 / 会话 token（PBKDF2 密码哈希）
- 每用户数据目录：data/users/<uid>/，各自有会话、记忆、待办、设置、画像、上传、知识库
- 首个注册用户自动继承旧版单用户数据（迁移一次）
- 每用户一套运行时上下文：LLM、MemoryBank、SessionStore、Settings、RAG、Inbox、Watch、Agent
- bind_user：把旧 agent 包的工具/记忆/待办全局绑定到当前用户（聊天时使用）

注意：聊天仍然是全局串行的（一次只处理一个会话），
这是旧 agent 包大量使用模块级全局状态带来的限制；第一阶段先保证正确性。
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import shutil
import threading
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

# 旧包的模块（main.py 启动时已把 backend 放进 sys.path）
import agent.core as _core
import agent.tools as _tools
import agent.memory as _memory
import agent.todo as _todo
import agent.emailer as _emailer

COOKIE_NAME = "xl_auth"
TOKEN_TTL = 30 * 24 * 3600  # 30 天

# 首个用户继承的旧版文件（相对 backend/data）
LEGACY_FILES = [
    "sessions.json", "memory.json", "todos.json", "settings.json",
    "profile.json", "persona.json", "understanding.json", "emotion.json",
    "interest_map.json", "notifications.json", "watch.json",
    "watch_state.json", "scheduler.json", "proactive_state.json",
]
LEGACY_DIRS = ["uploads", "knowledge"]


def _hash_password(password: str, salt: str) -> str:
    return hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), bytes.fromhex(salt), 200_000
    ).hex()


def _now() -> float:
    return time.time()


class UserContext:
    """一个用户的全部运行时对象与数据路径"""

    def __init__(self, uid: str, username: str, user_dir: Path):
        from agent.sessions import SessionStore
        from agent.memory import MemoryBank
        from agent.settings import Settings
        from agent.llm import LLM
        from agent.rag import RAGKnowledge
        from agent.inbox import Inbox
        from agent.watch import WatchList
        from agent.core import PersonalAgent
        from agent.config import DS_BASE_URL, DS_MODEL, DS_API_KEY

        self.uid = uid
        self.username = username
        self.dir = Path(user_dir)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()

        self.sessions_file = str(self.dir / "sessions.json")
        self.memory_file = str(self.dir / "memory.json")
        self.todos_file = str(self.dir / "todos.json")
        self.settings_file = str(self.dir / "settings.json")
        self.profile_file = self.dir / "profile.json"
        self.persona_file = self.dir / "persona.json"
        self.understanding_file = self.dir / "understanding.json"
        self.emotion_file = self.dir / "emotion.json"
        self.interest_map_file = self.dir / "interest_map.json"
        self.kb_dir = self.dir / "knowledge"
        self.kb_dir.mkdir(parents=True, exist_ok=True)
        self.uploads = self.dir / "uploads"
        self.uploads.mkdir(parents=True, exist_ok=True)

        self.settings = Settings(self.settings_file)
        key = str(self.settings.get("api_key") or "").strip() or DS_API_KEY
        base = str(self.settings.get("api_base") or "").strip() or DS_BASE_URL
        model = str(self.settings.get("api_model") or "").strip() or DS_MODEL
        self.llm = LLM(api_key=key, base_url=base, model=model)

        self.memory = MemoryBank(self.memory_file)
        self.sessions = SessionStore(self.sessions_file)
        self.kb = RAGKnowledge(str(self.kb_dir))
        try:
            self.kb.auto_load()
        except Exception:
            pass
        self.inbox = Inbox(str(self.dir / "notifications.json"))
        self.watch = WatchList(str(self.dir / "watch.json"))

        self.agent = PersonalAgent(llm_client=self.llm, memory_bank=self.memory)

        # 进程内缓存（理解度/情绪/兴趣映射）
        self.understanding_cache = {}
        self.emotion_cache = {}
        self.interest_map_cache = {}
        self.interest_map_analyzing = False
        self.understanding_analyzing = False
        self.emotion_analyzing = False
        self.understanding_dirty = True

    def load_agent_session(self, sid):
        self.agent.load(self.sessions.get_messages(sid))


class UserManager:
    """账号 + token + 用户上下文缓存"""

    def __init__(self, data_dir: Path):
        self.data_dir = Path(data_dir)
        self.users_dir = self.data_dir / "users"
        self.users_dir.mkdir(parents=True, exist_ok=True)
        self.auth_file = self.data_dir / "users.json"
        self.lock = threading.RLock()
        self.data = {"users": {}, "tokens": {}, "legacy_claimed": False}
        if self.auth_file.exists():
            try:
                loaded = json.loads(self.auth_file.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    self.data.update(loaded)
            except Exception:
                pass
        self._contexts: dict[str, UserContext] = {}
        self._clean_tokens()

    # ---------- 持久化 ----------
    def _save(self):
        tmp = self.auth_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, self.auth_file)

    def _clean_tokens(self):
        now = _now()
        tokens = self.data.get("tokens", {})
        dead = [t for t, v in tokens.items() if float(v.get("exp", 0)) < now]
        for t in dead:
            tokens.pop(t, None)
        if dead:
            self._save()

    # ---------- 账号 ----------
    def register(self, username: str, password: str, invite: str = ""):
        username = (username or "").strip()
        if len(username) < 2 or len(username) > 24:
            return None, "用户名需要 2-24 个字符"
        if len(password or "") < 4:
            return None, "密码至少 4 位"
        invite_code = os.environ.get("XIAOLI_INVITE_CODE", "").strip()
        with self.lock:
            users = self.data.get("users", {})
            # 第一个账号总是允许（初始化管理员）；之后必须匹配邀请码
            if users:
                if not invite_code:
                    return None, "注册已关闭：请在服务器 .env 配置 XIAOLI_INVITE_CODE"
                if (invite or "").strip() != invite_code:
                    return None, "邀请码不对"
            for u in users.values():
                if u.get("username") == username:
                    return None, "用户名已存在"
            uid = secrets.token_hex(6)
            salt = secrets.token_hex(16)
            self.data.setdefault("users", {})[uid] = {
                "username": username,
                "salt": salt,
                "hash": _hash_password(password, salt),
                "created_at": datetime.now().isoformat()[:19],
            }
            first = not self.data.get("legacy_claimed")
            user_dir = self.users_dir / uid
            user_dir.mkdir(parents=True, exist_ok=True)
            if first:
                self._migrate_legacy(user_dir)
                self.data["legacy_claimed"] = True
            self._save()
        return uid, ""

    def verify_password(self, uid: str, password: str) -> bool:
        u = self.data.get("users", {}).get(uid)
        if not u:
            return False
        return hmac.compare_digest(_hash_password(password, u["salt"]), u["hash"])

    def change_password(self, uid: str, old: str, new: str):
        with self.lock:
            if not self.verify_password(uid, old):
                return False, "原密码不对"
            if len(new or "") < 4:
                return False, "新密码至少 4 位"
            u = self.data["users"][uid]
            salt = secrets.token_hex(16)
            u["salt"] = salt
            u["hash"] = _hash_password(new, salt)
            # 改密后所有设备下线
            tokens = self.data.setdefault("tokens", {})
            for t in [k for k, v in tokens.items() if v.get("uid") == uid]:
                tokens.pop(t, None)
            self._save()
        return True, ""

    def logout_all(self, uid: str):
        with self.lock:
            tokens = self.data.setdefault("tokens", {})
            for t in [k for k, v in tokens.items() if v.get("uid") == uid]:
                tokens.pop(t, None)
            self._save()

    def login(self, username: str, password: str):
        username = (username or "").strip()
        with self.lock:
            self._clean_tokens()
            for uid, u in self.data.get("users", {}).items():
                if u.get("username") == username:
                    if hmac.compare_digest(_hash_password(password, u["salt"]), u["hash"]):
                        return self._new_token(uid), ""
                    return None, "密码不对"
        return None, "用户不存在"

    def _new_token(self, uid: str) -> str:
        token = secrets.token_urlsafe(32)
        self.data.setdefault("tokens", {})[token] = {
            "uid": uid, "exp": _now() + TOKEN_TTL,
        }
        self._save()
        return token

    def logout(self, token: str):
        with self.lock:
            self.data.setdefault("tokens", {}).pop(token or "", None)
            self._save()

    def uid_for_token(self, token: str):
        if not token:
            return None
        with self.lock:
            item = self.data.setdefault("tokens", {}).get(token)
            if not item:
                return None
            if float(item.get("exp", 0)) < _now():
                self.data["tokens"].pop(token, None)
                self._save()
                return None
            return item.get("uid")

    def username(self, uid: str) -> str:
        u = self.data.get("users", {}).get(uid) or {}
        return u.get("username", "")

    # ---------- 迁移 ----------
    def _migrate_legacy(self, user_dir: Path):
        """首个用户继承旧版单用户数据（复制，不移动，旧文件保留作备份）"""
        for name in LEGACY_FILES:
            src = self.data_dir / name
            if src.exists():
                try:
                    shutil.copy2(src, user_dir / name)
                except Exception:
                    pass
        for name in LEGACY_DIRS:
            src = self.data_dir / name
            if src.exists():
                try:
                    shutil.copytree(src, user_dir / name, dirs_exist_ok=True)
                except Exception:
                    pass

    # ---------- 上下文 ----------
    def context(self, uid: str) -> UserContext | None:
        if not uid or uid not in self.data.get("users", {}):
            return None
        with self.lock:
            ctx = self._contexts.get(uid)
            if ctx is None:
                ctx = UserContext(uid, self.username(uid), self.users_dir / uid)
                self._contexts[uid] = ctx
            return ctx

    def context_for_token(self, token: str):
        uid = self.uid_for_token(token)
        return self.context(uid) if uid else None


# ------------------------------------------------------------
# 把旧 agent 包的模块级全局绑定到某个用户（聊天期间使用）
# ------------------------------------------------------------
_SCOPE_LOCK = threading.RLock()


@contextmanager
def bind_user(ctx: UserContext):
    with _SCOPE_LOCK:
        saved = {
            "todo_file": getattr(_tools, "TODO_FILE", None),
            "data_dir": getattr(_tools, "DATA_DIR", None),
            "kb": getattr(_tools, "kb", None),
            "settings": getattr(_tools, "settings", None),
            "watch": getattr(_tools, "watch", None),
            "core_kb": getattr(_core, "kb", None),
            "mem_llm": getattr(_memory, "llm", None),
            "mem_kb": getattr(_memory, "kb", None),
            "todo_llm": getattr(_todo, "llm", None),
            "email_settings": getattr(_emailer, "settings", None),
        }
        _tools.TODO_FILE = ctx.todos_file
        _tools.DATA_DIR = str(ctx.dir)
        _tools.kb = ctx.kb
        _tools.settings = ctx.settings
        _tools.watch = ctx.watch
        _core.kb = ctx.kb
        _memory.llm = ctx.llm
        _memory.kb = ctx.kb
        _todo.llm = ctx.llm
        _emailer.settings = ctx.settings
        try:
            yield ctx
        finally:
            _tools.TODO_FILE = saved["todo_file"]
            _tools.DATA_DIR = saved["data_dir"]
            _tools.kb = saved["kb"]
            _tools.settings = saved["settings"]
            _tools.watch = saved["watch"]
            _core.kb = saved["core_kb"]
            _memory.llm = saved["mem_llm"]
            _memory.kb = saved["mem_kb"]
            _todo.llm = saved["todo_llm"]
            _emailer.settings = saved["email_settings"]
