"""
推送模块 —— 每日资讯摘要 + 晚间鼓励语（对齐老师范式）

流程：记忆提兴趣 → Tavily 搜索 → LLM 个性化生成 → 收件箱 + 邮箱

和 notify.py 旧版的区别：这里只负责"生成一条推送内容"，不再碰"几点触发"
（触发交给 scheduler.py）。这样一个函数做一件事，好懂也好测。
"""

from datetime import datetime

from .config import NEWS_QUERY
from .llm import llm
from .memory import memory
from .inbox import inbox
from .emailer import send_email, md_to_html
from .tools import _search_tavily


# ================================================================
# 每日资讯摘要
# ================================================================
def generate_news() -> dict:
    """按用户兴趣搜资讯 → LLM 生成个性化摘要 → 收件箱 + 邮箱"""
    interests = memory.top_interests(limit=3) or [NEWS_QUERY]

    # 1. 按兴趣标签分别搜索候选资讯
    candidates = []
    seen_urls = set()
    for kw in interests:
        for r in _search_tavily(kw, max_results=3):
            url = r.get("url", "")
            if url and url in seen_urls:
                continue
            seen_urls.add(url)
            candidates.append({
                "tag": kw,
                "title": r.get("title", "无标题"),
                "url": url,
                "snippet": (r.get("content", "") or "")[:150],
            })
    if not candidates:
        return {"ok": False, "msg": "未检索到资讯（Tavily 可能失败）"}

    # 2. LLM 生成一份"懂用户"的摘要
    now = datetime.now()
    cand_text = "\n".join(
        f"[{c['tag']}] {c['title']} ({c['url']})\n  {c['snippet']}" for c in candidates
    )
    prompt = f"""你是个人助手"小璃"。基于用户兴趣为 TA 写一份《今日资讯》摘要。
用户感兴趣的话题: {interests}
要求：
1. 每条一句话讲清内容，格式: 标题 — 摘要 ([链接](url))，最多 6 条
2. 开头加一句个性化的话，说明为什么选这些（联系用户兴趣）
3. 开头第一行固定为: **今日精选 · {now.strftime('%m月%d日')}**

候选资讯:
{cand_text}"""
    try:
        digest = llm.chat_simple(prompt, temperature=0.5).strip()
    except Exception as e:
        print(f"⚠️ 资讯摘要 LLM 失败：{type(e).__name__}")
        digest = "\n".join(f"- {c['title']} {c['url']}" for c in candidates[:6])

    # 3. 收件箱 + 邮箱
    inbox.push("news", f"今日资讯 · {' · '.join(interests)}", digest)
    mail = send_email(f"小璃 · 今日资讯 {now.strftime('%m月%d日')}", md_to_html(digest))
    return {"ok": True, "msg": f"✅ 已推送资讯（{len(candidates)} 条候选）| 邮件: {mail}"}


# ================================================================
# 晚间鼓励语
# ================================================================
def generate_encouragement() -> dict:
    """结合记忆与待办，生成个性化晚间鼓励语 → 收件箱 + 邮箱"""
    from .tools import _load_todos

    now = datetime.now()
    mem_summary = memory.get_summary()
    todos = [t for t in _load_todos() if not t.get("done")][:5]
    todo_str = "\n".join(
        f"- {t['title']}" + (f" (截止 {t['due']})" if t.get("due") else "")
        for t in todos
    ) or "暂无待办"

    prompt = f"""你是用户的 AI 伙伴"小璃"，已陪伴 TA 很久。请写一条今晚睡前推送的鼓励语。
要求：
1. 温暖、真诚、简短（2-4 句），像朋友说话，不是客服套话
2. 结合下面的用户记忆与待办，提到具体的事，让 TA 感到被理解
3. 如果记忆里有用户的名字就称呼名字，没有就用"你"

用户记忆:
{mem_summary}

用户当前待办:
{todo_str}"""
    try:
        text = llm.chat_simple(prompt, temperature=0.9).strip()
    except Exception as e:
        print(f"⚠️ 鼓励语 LLM 失败：{type(e).__name__}")
        text = "晚安。今天的你已经做得很好了，明天继续加油。"

    inbox.push("encourage", f"晚安 · {now.strftime('%m月%d日')}", text)
    mail = send_email(f"小璃 · 晚安 {now.strftime('%m月%d日')}", md_to_html(text))
    return {"ok": True, "msg": f"✅ 鼓励语已生成 | 邮件: {mail}"}
