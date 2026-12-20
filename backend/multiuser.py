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
import asyncio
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
from agent.workspace import WORKSPACE_DEFAULT, check_entry, current_workspace
from agent.storage import save_json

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


# ------------------------------------------------------------
# 工作区：文件工具（create_file / read_file / list_files）的沙箱根目录
# 每个用户在自己的数据目录下有一个可命名的工作区文件夹，默认叫「默认」
# ------------------------------------------------------------
import re as _re

_WS_NAME_RE = _re.compile(r"^[\w一-鿿][\w一-鿿 ·\-（）()]{0,23}$")
_WS_RESERVED = {"uploads", "knowledge", "con", "prn", "aux", "nul"}


def clean_workspace_name(name: str):
    """校验工作区名称；不合法返回 None。只允许单个文件夹名，不能带路径。"""
    name = (name or "").strip()
    if not name or name in (".", ".."):
        return None
    if "/" in name or "\\" in name or name.startswith("."):
        return None
    if name.lower() in _WS_RESERVED or _re.fullmatch(r"(?:com|lpt)[1-9¹²³]", name.lower()):
        return None
    if not _WS_NAME_RE.match(name):
        return None
    return name


def _now() -> float:
    return time.time()


def api_config(settings, granted):
    """没有自备凭据时，忽略历史配置中的自定义地址和模型。"""
    from agent.config import DS_BASE_URL, DS_MODEL, DS_API_KEY
    own = str(settings.get("api_key") or "").strip()
    if not own:
        return "", DS_API_KEY if granted else "", DS_BASE_URL, DS_MODEL
    return (own, own, str(settings.get("api_base") or "").strip() or DS_BASE_URL,
            str(settings.get("api_model") or "").strip() or DS_MODEL)


class UserContext:
    """一个用户的全部运行时对象与数据路径"""

    def __init__(self, uid: str, username: str, user_dir: Path, api_granted: bool = True):
        from agent.sessions import SessionStore
        from agent.memory import MemoryBank
        from agent.settings import Settings
        from agent.llm import LLM
        from agent.rag import RAGKnowledge
        from agent.inbox import Inbox
        from agent.watch import WatchList
        from agent.core import PersonalAgent

        self.uid = uid
        self.username = username
        self.dir = Path(user_dir)
        check_entry(self.dir, directory=True, allow_missing=True)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()

        self.turn_lock = asyncio.Lock()
        self.jobs_lock = threading.Lock()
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

        # api_granted=True：注册时填了邀请码（或站长本人），可以使用服务器共享的 API Key；
        # False：注册时没填邀请码，必须自己在「功能配置」里填 Key，用自己的额度。
        self.api_granted = bool(api_granted)
        self.settings = Settings(self.settings_file)

        # 工作区目录：文件工具只能读写这里，不碰会话/记忆等内部 JSON
        ws_raw = str(self.settings.get("workspace_name") or "").strip()
        ws_name = clean_workspace_name(ws_raw) or WORKSPACE_DEFAULT
        ws_dir = self.dir / ws_name
        try:
            check_entry(ws_dir, directory=True, allow_missing=True)
        except ValueError:
            ws_name = WORKSPACE_DEFAULT
            ws_dir = self.dir / ws_name
            check_entry(ws_dir, directory=True, allow_missing=True)
        ws_dir.mkdir(parents=True, exist_ok=True)
        self.workspace_name = ws_name
        self.workspace_dir = ws_dir

        self.own_key, key, base, model = api_config(self.settings, self.api_granted)
        self.has_key = bool(key)
        self.llm = LLM(api_key=key, base_url=base, model=model)

        self.memory = MemoryBank(self.memory_file)
        self.sessions = SessionStore(self.sessions_file)
        self.kb = RAGKnowledge(str(self.kb_dir))
        self.kb.memory = self.memory
        self.inbox = Inbox(str(self.dir / "notifications.json"))
        self.watch = WatchList(str(self.dir / "watch.json"))

        self.agent = PersonalAgent(llm_client=self.llm, memory_bank=self.memory, knowledge=self.kb)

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

    def set_workspace_name(self, name: str):
        """改名 / 切换工作区。
        - 新名字不存在：把当前工作区文件夹改名过去（文件保留）
        - 新名字已存在（之前用过的工作区）：直接切过去
        """
        clean = clean_workspace_name(name)
        if not clean:
            return False, "名称只能包含中文、字母、数字、空格和 - _ ·，1-24 个字符，不能叫 uploads / knowledge"
        old = self.workspace_dir
        new = self.dir / clean
        try:
            check_entry(self.dir, directory=True)
            check_entry(old, directory=True)
            check_entry(new, directory=True, allow_missing=True)
        except (ValueError, OSError):
            return False, "此工作区目录不可用，请检查名称和权限"
        if clean == self.workspace_name:
            return True, ""
        renamed = False
        if new.exists():
            if not new.is_dir():
                return False, "这个名称已被占用，换一个吧"
        else:
            try:
                if old.is_dir():
                    old.rename(new)
                    renamed = True
                else:
                    new.mkdir(parents=True, exist_ok=True)
            except OSError:
                return False, "工作区改名失败，请检查目录权限"
        try:
            self.settings.set("workspace_name", clean)
        except OSError:
            if renamed:
                new.rename(old)
            return False, "无法保存工作区名称，已保留原目录"
        self.workspace_name = clean
        self.workspace_dir = new
        return True, ""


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
            loaded = json.loads(self.auth_file.read_text(encoding="utf-8"))
            if (not isinstance(loaded, dict) or not isinstance(loaded.get("users"), dict)
                    or not isinstance(loaded.get("tokens", {}), dict)):
                raise ValueError("账号索引损坏，已停止加载并保留原件")
            self.data.update(loaded)
        self._contexts: dict[str, UserContext] = {}
        # 兼容旧账号：升级前能注册的账号都持有邀请码，默认保留共享 API 权限
        migrated = False
        for u in self.data.get("users", {}).values():
            if isinstance(u, dict) and "api_granted" not in u:
                u["api_granted"] = True
                migrated = True
        if migrated:
            self._save()
        self._clean_tokens()

    # ---------- 持久化 ----------
    def _save(self):
        save_json(self.auth_file, self.data)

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
        invite = (invite or "").strip()
        with self.lock:
            users = self.data.get("users", {})
            # 第一个账号总是允许（初始化站长）；之后：
            # - 填了邀请码且匹配 → 可以用服务器共享 API
            # - 不填邀请码 → 正常注册，但只能用自己配置的 API Key
            # - 填了但不对 → 提示错误，避免以为自己拿到了共享权限
            if not users:
                granted = True
            elif invite:
                if not invite_code or invite != invite_code:
                    return None, "邀请码不对；不填邀请码也可以注册，但需要自己配置 API Key"
                granted = True
            else:
                granted = False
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
                "api_granted": granted,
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
                u = self.data.get("users", {}).get(uid) or {}
                ctx = UserContext(uid, self.username(uid), self.users_dir / uid,
                                  api_granted=bool(u.get("api_granted", True)))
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
        workspace_token = current_workspace.set(ctx.workspace_dir)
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
            current_workspace.reset(workspace_token)
            _tools.kb = saved["kb"]
            _tools.settings = saved["settings"]
            _tools.watch = saved["watch"]
            _core.kb = saved["core_kb"]
            _memory.llm = saved["mem_llm"]
            _memory.kb = saved["mem_kb"]
            _todo.llm = saved["todo_llm"]
            _emailer.settings = saved["email_settings"]
