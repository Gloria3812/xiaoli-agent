"""
工具模块 —— 所有工具的定义 + 实现
工具：web_search（联网搜索）、web_fetch（网页抓取）、weather（天气）、
      create_file（写文件）、read_file（读文件）、list_files（列目录）、
      kb_search（知识库检索）、kb_add（添加知识）、kb_status（知识库状态）、
      todo_add / todo_list / todo_done（待办）

一个工具分两半：
    ① 说明书（TOOL_DEFS）—— 用 JSON 告诉模型"有哪些工具、每个要什么参数"
    ② 实现（tool_xxx 函数）—— 模型点名后，我们真正去执行的动作
"""

import json
from .storage import save_json, storage_lock
from .runtime import current_user, count
import os
import re
from datetime import datetime
from pathlib import Path

import requests

from .config import TAVILY_API_KEY, TAVILY_URL, WEATHER_URL, TODO_FILE
from .workspace import create_document, current_workspace, workspace_path
from .rag import kb
from .watch import watch
from .settings import settings


# ============================================================
# ① 工具说明书（DeepSeek function calling 格式）
# ============================================================
TOOL_DEFS = [
    # ── 联网搜索 ──
    {"type": "function", "function": {
        "name": "web_search",
        "description": "联网搜索，返回相关网页的标题、链接和摘要。需要最新信息、事实或不确定的内容时用它，不要凭记忆回答。",
        "parameters": {"type": "object", "properties": {
            "query": {"type": "string", "description": "搜索关键词"},
            "max_results": {"type": "integer", "description": "最多返回几条结果，默认5"},
        }, "required": ["query"]},
    }},
    # ── 网页抓取 ──
    {"type": "function", "function": {
        "name": "web_fetch",
        "description": "抓取指定网页的正文文字。拿到搜索结果的链接后，用它可以打开网页读全文。",
        "parameters": {"type": "object", "properties": {
            "url": {"type": "string", "description": "网页地址，例如 https://..."},
        }, "required": ["url"]},
    }},
    # ── 天气 ──
    {"type": "function", "function": {
        "name": "weather",
        "description": "查询某个城市的当前天气，含温度、湿度、风速和出行建议。",
        "parameters": {"type": "object", "properties": {
            "city": {"type": "string", "description": "城市名，例如 Beijing 或 北京"},
        }, "required": ["city"]},
    }},
    {"type": "function", "function": {
        "name": "set_home_city",
        "description": "设置/更改每日天气的默认城市。用户说「把天气改成XX」「以后天气显示XX」「默认城市换成XX」时用它更新，之后每日天气通知就用这个新城市。",
        "parameters": {"type": "object", "properties": {
            "city": {"type": "string", "description": "新的默认城市名，例如 合肥"},
        }, "required": ["city"]},
    }},
    # ── 文件操作 ──
    {"type": "function", "function": {
        "name": "create_file",
        "description": "在工作区创建文件，重名自动编号。仅在用户明确要求修改原文件时设置 overwrite=true。告知用户工具返回的实际保存路径。",
        "parameters": {"type": "object", "properties": {
            "path": {"type": "string", "description": "文件名，例如 '笔记.txt'"},
            "content": {"type": "string", "description": "要写入的内容"},
            "overwrite": {"type": "boolean", "description": "仅明确修改原件时为 true，保留修改前的版本。默认 false。"},
        }, "required": ["path", "content"]},
    }},
    {"type": "function", "function": {
        "name": "read_file",
        "description": "读取用户工作区里某个文件的内容。",
        "parameters": {"type": "object", "properties": {
            "path": {"type": "string", "description": "文件名，例如 '笔记.txt'"},
        }, "required": ["path"]},
    }},
    {"type": "function", "function": {
        "name": "list_files",
        "description": "列出用户工作区里的所有文件。",
        "parameters": {"type": "object", "properties": {
            "path": {"type": "string", "description": "子目录，默认根目录，可留空"},
        }, "required": []},
    }},
    # ── 知识库 ──
    {"type": "function", "function": {
        "name": "kb_search",
        "description": "检索本地知识库，返回与问题最相关的片段。回答用户问题前优先用它。",
        "parameters": {"type": "object", "properties": {
            "query": {"type": "string", "description": "搜索查询"},
            "top_k": {"type": "integer", "description": "返回几段，默认3"},
        }, "required": ["query"]},
    }},
    {"type": "function", "function": {
        "name": "kb_add",
        "description": "把一段文本加入知识库（以后能被 kb_search 检索到）。",
        "parameters": {"type": "object", "properties": {
            "content": {"type": "string", "description": "要加入知识库的内容"},
            "source": {"type": "string", "description": "来源标签，默认 manual"},
        }, "required": ["content"]},
    }},
    {"type": "function", "function": {
        "name": "kb_status",
        "description": "查看知识库当前状态（有多少片段、来自哪些文件）。",
        "parameters": {"type": "object", "properties": {}, "required": []},
    }},
    # ── 待办 ──
    {"type": "function", "function": {
        "name": "todo_add",
        "description": "添加一条待办事项。用户要求「某个时间提醒我做某事」时也用它：把 due 写成 YYYY-MM-DD HH:MM，到点系统会自动发邮件/站内提醒。",
        "parameters": {"type": "object", "properties": {
            "title": {"type": "string", "description": "待办标题，如 '交作业'"},
            "due": {"type": "string", "description": "截止时间：YYYY-MM-DD，或用户说了具体时间时用 YYYY-MM-DD HH:MM；没有则留空"},
        }, "required": ["title"]},
    }},
    {"type": "function", "function": {
        "name": "todo_list",
        "description": "查看当前所有待办事项。",
        "parameters": {"type": "object", "properties": {}, "required": []},
    }},
    {"type": "function", "function": {
        "name": "todo_done",
        "description": "把某条待办标记为已完成。",
        "parameters": {"type": "object", "properties": {
            "todo_id": {"type": "integer", "description": "待办的编号 id"},
        }, "required": ["todo_id"]},
    }},
    # ── 时间 ──
    {"type": "function", "function": {
        "name": "get_time",
        "description": "获取当前真实的日期和时间（含星期）。用户问「现在几点 / 今天几号 / 星期几 / 还有多久到某时间」时，必须先调用它；不要凭历史消息或记忆里出现过的时间回答。",
        "parameters": {"type": "object", "properties": {}, "required": []},
    }},
    # ── 关键词监控（主动服务）──
    {"type": "function", "function": {
        "name": "watch_add",
        "description": "开始监控某个关键词。用户说「帮我盯着/关注/监控 XX」时用它。后台会定时搜索，有新消息就推送通知。",
        "parameters": {"type": "object", "properties": {
            "keyword": {"type": "string", "description": "要监控的关键词，如 '比特币价格'"},
        }, "required": ["keyword"]},
    }},
    {"type": "function", "function": {
        "name": "watch_list",
        "description": "查看当前正在监控的所有关键词。",
        "parameters": {"type": "object", "properties": {}, "required": []},
    }},
    {"type": "function", "function": {
        "name": "watch_remove",
        "description": "取消监控某个关键词。",
        "parameters": {"type": "object", "properties": {
            "keyword": {"type": "string", "description": "要取消监控的关键词"},
        }, "required": ["keyword"]},
    }},
]


# ============================================================
# 路径防护：只允许读写 data 目录里的文件
# 防止模型（或用户）让它去读 C:\ 下不该读的东西
# ============================================================
def _safe_path(path: str) -> Path:
    base = current_workspace.get()
    if base is None:
        raise ValueError("尚未绑定用户工作区")
    return workspace_path(base, path)


# ============================================================
# ② 工具实现
# ============================================================
def _search_tavily(query: str, max_results: int = 5) -> list:
    """调用 Tavily 搜索，返回结构化结果列表 [{title, url, content}]。

    供两个地方用：工具 web_search 把它格式化成文本给模型看；
    主动服务（watch.py / pusher.py）拿它直接构建"可点击的资讯列表"。
    失败时返回空列表（不区分是网络错误还是没结果）。
    """
    if not TAVILY_API_KEY:
        return []
    count("search")
    try:
        resp = requests.post(
            TAVILY_URL,
            json={"api_key": TAVILY_API_KEY, "query": query, "max_results": max_results},
            timeout=20,
        )
        resp.raise_for_status()
        return resp.json().get("results", [])
    except Exception:
        count("search_failed")
        return []


def tool_web_search(query: str, max_results: int = 5) -> str:
    """联网搜索：把关键词发给 Tavily，返回标题+链接+摘要"""
    results = _search_tavily(query, max_results)
    if not results:
        return "没有搜到相关结果"
    lines = []
    for i, r in enumerate(results, 1):
        title = r.get("title", "无标题")
        url = r.get("url", "")
        snippet = (r.get("content", "") or "")[:200]
        lines.append(f"{i}. {title}\n   {url}\n   {snippet}")
    return "\n\n".join(lines)


def tool_web_fetch(url: str) -> str:
    """抓取网页正文：发 GET 请求 → 剥掉 HTML 标签 → 只留文字"""
    try:
        resp = requests.get(
            url,
            headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"},
            timeout=15,
        )
        resp.raise_for_status()
        # 下面三行：把网页里的 <script>/<style>/各种<标签> 剥掉，只留看得见的文字
        text = re.sub(r"<script[^>]*>.*?</script>", "", resp.text, flags=re.DOTALL | re.IGNORECASE)
        text = re.sub(r"<style[^>]*>.*?</style>", "", text, flags=re.DOTALL | re.IGNORECASE)
        text = re.sub(r"<[^>]+>", "", text)
        text = re.sub(r"\s+", " ", text).strip()
        if len(text) > 3000:
            text = text[:3000] + "\n...(内容已截断)"
        return text if text else "(页面没有文字内容)"
    except Exception as e:
        return f"抓取失败：{e}"


def _weather_data(city: str) -> dict:
    """查询天气，返回结构化字段（供前端"固定天气小框"直接渲染）"""
    try:
        resp = requests.get(WEATHER_URL.format(city=city), timeout=10)
        if resp.status_code != 200:
            return {"ok": False, "error": f"HTTP {resp.status_code}"}
        data = resp.json()
        cur = data["current_condition"][0]
        temp = cur["temp_C"]
        desc = cur["weatherDesc"][0]["value"]
        humidity = cur["humidity"]
        wind = cur["windspeedKmph"]
        feels = cur["FeelsLikeC"]
        advice = _weather_advice(int(temp), desc, int(wind))
        return {
            "ok": True,
            "temp": temp,
            "desc": desc,
            "humidity": humidity,
            "wind": wind,
            "feels": feels,
            "advice": advice,
        }
    except Exception as e:
        return {"ok": False, "error": str(e)}


def tool_weather(city: str) -> str:
    """查询城市天气（wttr.in 免费接口，带出行建议）—— 给模型看的文本版"""
    d = _weather_data(city)
    if not d.get("ok"):
        return f"天气查询失败：{d.get('error')}"
    return f"""{city} 当前天气：
🌡 温度：{d['temp']}°C（体感 {d['feels']}°C）
🌤 天气：{d['desc']}
💧 湿度：{d['humidity']}%
💨 风速：{d['wind']} km/h

🚗 出行建议：{d['advice']}"""


def _weather_advice(temp: int, desc: str, wind: int) -> str:
    """根据温度/天气/风速，拼一句出行建议"""
    advice = []
    if "rain" in desc.lower() or "drizzle" in desc.lower():
        advice.append("带伞！")
    if temp > 35:
        advice.append("高温预警，注意防暑，减少户外活动")
    elif temp > 30:
        advice.append("天气较热，建议穿轻薄衣物，多喝水")
    elif temp < 10:
        advice.append("天气较冷，注意保暖，穿厚外套")
    elif temp < 0:
        advice.append("寒冷天气，尽量减少外出")
    if wind > 30:
        advice.append("风力较大，注意防风")
    if not advice:
        advice.append("天气不错，适合出行")
    return "；".join(advice)


def tool_create_file(path: str, content: str, overwrite: bool = False) -> str:
    base = current_workspace.get()
    if base is None:
        raise ValueError("尚未绑定用户工作区")
    full, edited = create_document(base, path, content, overwrite)
    action = "已修改" if edited else "已创建"
    return f"文件{action}：{full.relative_to(base).as_posix()}\n{len(content)} 字符，保存在工作区「{base.name}」"


def tool_read_file(path: str) -> str:
    """读取工作区里的文件"""
    full = _safe_path(path)
    try:
        with open(full, "r", encoding="utf-8") as f:
            content = f.read()
        return content[:3000] + ("\n...(内容已截断)" if len(content) > 3000 else "")
    except FileNotFoundError:
        return f"文件不存在：{path}"


def tool_list_files(path: str = ".") -> str:
    """列出工作区里的文件"""
    full = _safe_path(path)
    try:
        items = os.listdir(full)
    except FileNotFoundError:
        return f"目录不存在：{path}"
    items.sort()
    lines = []
    for name in items:
        try:
            child = workspace_path(full, name)
            lines.append(f"  {'📁' if child.is_dir() else '📄'} {name}")
        except (OSError, ValueError):
            continue
    return "\n".join(lines) if lines else "目录为空"


# ── 知识库 ──
def _resource(name, fallback):
    ctx = current_user.get()
    return getattr(ctx, name) if ctx is not None else fallback


def tool_kb_search(query: str, top_k: int = 3) -> str:
    """检索知识库"""
    return _resource("kb", kb).search_formatted(query, top_k)


def tool_kb_add(content: str, source: str = "manual") -> str:
    """添加内容到知识库"""
    return _resource("kb", kb).add_text(content, source)


def tool_kb_status() -> str:
    """查看知识库状态"""
    return _resource("kb", kb).status()


# ── 待办管理 ──
def _load_todos() -> list:
    path = _resource("todos_file", TODO_FILE)
    if not os.path.exists(path):
        return []
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def _save_todos(todos: list):
    save_json(_resource("todos_file", TODO_FILE), todos)


def tool_todo_add(title: str, due: str = "") -> str:
    """添加一条待办"""
    todos = _load_todos()
    # 简单去重：已有相同标题且未完成，就不再重复加
    for t in todos:
        if t["title"] == title and not t["done"]:
            return f"待办已存在，无需重复添加：{title}"
    # 用现有最大 id + 1，而不是 len+1：删除后再加不会撞号
    next_id = max((t.get("id", 0) for t in todos), default=0) + 1
    todos.append({
        "id": next_id,
        "title": title,
        "due": due,
        "done": False,
        "created_at": datetime.now().isoformat()[:19],
    })
    _save_todos(todos)
    return f"✅ 待办已添加：{title}" + (f"（截止：{due}）" if due else "")


def tool_todo_list() -> str:
    """列出所有待办"""
    todos = _load_todos()
    if not todos:
        return "暂无待办事项"
    lines = ["📋 待办列表："]
    for t in todos:
        mark = "✅" if t["done"] else "⬜"
        due = f" 📅{t['due']}" if t.get("due") else ""
        lines.append(f"  {mark} [{t['id']}] {t['title']}{due}")
    return "\n".join(lines)


def tool_todo_done(todo_id: int) -> str:
    """标记某条待办为已完成"""
    with storage_lock:
        return _complete_todo(todo_id)


def _complete_todo(todo_id):
    todos = _load_todos()
    for t in todos:
        if t["id"] == todo_id:
            t["done"] = True
            _save_todos(todos)
            return f"✅ 待办已完成：[{todo_id}] {t['title']}"
    return f"找不到编号为 {todo_id} 的待办"


# ── 关键词监控（主动服务）──
def tool_watch_add(keyword: str) -> str:
    """开始监控某个关键词"""
    return _resource("watch", watch).add(keyword)


def tool_watch_list() -> str:
    """查看正在监控的关键词"""
    kws = _resource("watch", watch).all()
    if not kws:
        return "当前没有监控任何关键词"
    return "🔭 正在监控：" + "、".join(kws)


def tool_watch_remove(keyword: str) -> str:
    """取消监控某个关键词"""
    return _resource("watch", watch).remove(keyword)


# ── 天气城市（设置）──
def tool_set_home_city(city: str) -> str:
    """更改每日天气的默认城市（顶部天气小框会跟着变）"""
    city = (city or "").strip()
    if not city:
        return "城市名不能为空"
    _resource("settings", settings).set("home_city", city)
    return f"✅ 已把每日天气默认城市改成「{city}」，顶部天气框稍后自动刷新"


# ── 当前时间 ──
def tool_get_time() -> str:
    """返回真实的当前时间。

    时间由代码现场取，模型不能靠历史消息里"之前说过的时间"来回答。
    """
    now = datetime.now()
    weekdays = ["星期一", "星期二", "星期三", "星期四", "星期五", "星期六", "星期日"]
    return f"当前时间：{now.strftime('%Y-%m-%d %H:%M:%S')}（{weekdays[now.weekday()]}）"


# ============================================================
# 工具注册表：名字 -> 函数
# 模型叫哪个工具名，我们就去查表执行对应的函数
# ============================================================
TOOL_MAP = {
    "get_time": tool_get_time,
    "web_search": tool_web_search,
    "web_fetch": tool_web_fetch,
    "weather": tool_weather,
    "create_file": tool_create_file,
    "read_file": tool_read_file,
    "list_files": tool_list_files,
    "kb_search": tool_kb_search,
    "kb_add": tool_kb_add,
    "kb_status": tool_kb_status,
    "todo_add": tool_todo_add,
    "todo_list": tool_todo_list,
    "todo_done": tool_todo_done,
    "watch_add": tool_watch_add,
    "watch_list": tool_watch_list,
    "watch_remove": tool_watch_remove,
    "set_home_city": tool_set_home_city,
}
