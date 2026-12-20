"""
待办检测模块 —— 从对话里自动识别"用户想做什么事"
这是"人格"的另一半：主动帮忙记待办。

工作方式（每次对话结束后触发）：
    1. 把这段对话交给 LLM 判断：里面有没有"要做的事"？
    2. 有的话，提取出待办标题 + 截止时间
    3. 对比已有待办，避免重复添加
    4. 存进 data/todos.json

打个比方：助手不光聊天，还会"顺手帮你记个备忘"——
你说"我明天要交作业"，它就把"交作业"写进待办清单。
"""

import json
from .llm import llm


TODO_DETECT_PROMPT = """你是一个待办事项检测助手。分析下面的用户-AI对话，判断有没有"要做的事"。

符合待办的情况：
- 用户明确说要做什么事、完成什么任务
- 用户提到了截止日期或时间
- 用户和 AI 约定了要做某事
- 用户表达了需要被提醒的事情

如果对话只是普通问答、没有待办 → has_todo 填 false。

已有待办（避免重复添加）:
{existing_todos}

严格按下面的 JSON 格式回复（只输出 JSON，不要其他文字）：
{{
  "has_todo": true | false,
  "todos": [
    {{"title": "待办标题", "due": "截止时间(YYYY-MM-DD；用户说了具体几点就写 YYYY-MM-DD HH:MM；没有则为空字符串)"}}
  ],
  "reason": "判断原因"
}}

对话：
用户: {user_msg}
AI: {ai_msg}"""


def detect_todos(user_msg: str, ai_msg: str, existing_todos: list = None, *, client=None, reference_time="") -> dict:
    """分析对话，检测待办事项"""
    existing = existing_todos or []
    existing_str = json.dumps(existing, ensure_ascii=False, indent=2)
    if existing_str == "[]":
        existing_str = "暂无待办"

    prompt = TODO_DETECT_PROMPT.format(
        user_msg=user_msg[:1500],
        ai_msg=ai_msg[:1500],
        existing_todos=existing_str,
    )

    if reference_time:
        prompt += "\n相对日期以原对话时间 " + reference_time + " 为准。"
    try:
        result = (client or llm).chat_simple(prompt, temperature=0.1)
        result = result.strip()
        if result.startswith("```json"):
            result = result[7:]
        if result.startswith("```"):
            result = result[3:]
        if result.endswith("```"):
            result = result[:-3]
        return json.loads(result.strip())
    except Exception as e:
        if client is not None:
            raise
        return {"has_todo": False, "todos": [], "reason": f"检测失败: {e}"}
