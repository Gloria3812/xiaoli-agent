"""
记忆模块 —— 让助手"记住"用户说过的重要信息
这是"人格"的一半：长期记忆。

工作方式（每次对话结束后触发）：
    1. 把这段对话（用户说了啥 + AI 答了啥）交给 LLM 判断
    2. LLM 返回 JSON：{"action": "create/update/skip", "content": "..."}
       - create：用户说了值得记的新信息 → 新增一条记忆
       - update：新信息修正了旧记忆 → 覆盖旧记忆
       - skip：只是闲聊，没什么值得记的 → 不处理
    3. 按 action 执行，存进 data/memory.json（硬盘，重启也不丢）
    4. 新记忆同步进知识库（RAG），下次能检索到
    5. 下次对话时，把记忆摘要塞进系统提示词，助手就"记得"了

打个比方：这就是助手的"记事本"，重要的事记下来，下次见你还认得你。
"""

import json
import os
from datetime import datetime

from .config import MEMORY_FILE, DATA_DIR
from .llm import llm
from .rag import kb


# 交给 LLM 的判断模板：告诉它"什么样的话值得记"
JUDGE_PROMPT = """你是一个记忆管理助手。分析下面的用户-AI对话，判断用户消息里有没有值得长期记住的信息。

值得长期记住的信息包括：
- 用户个人信息（姓名、年龄、职业、学校、专业等）
- 用户偏好和习惯（喜欢的食物、音乐、运动、编程语言等）
- 用户的经历（做过什么项目、去过哪里、参加什么活动等）
- 用户进行中的事和计划（正在做什么、打算做什么、截止日期等）

按下面的 JSON 格式回复（只输出 JSON，不要其他文字）：
{{
  "action": "create" | "update" | "skip",
  "content": "要记的内容，用第三人称，如'用户喜欢喝咖啡'（skip 时留空）",
  "tags": ["兴趣或偏好的关键词，如 '咖啡'、'AI'（没有就留空数组）"]
}}

说明：
- 有新的、值得长期记的信息 → action="create"
- 新信息修正了之前记过的内容 → action="update"
- 只是闲聊、没有实质信息 → action="skip"
- tags 用于给用户做"兴趣画像"：把这条记忆里的兴趣/偏好抽成 1~3 个短关键词，之后资讯推送会按这些关键词来找内容；纯个人信息（如姓名、学校）可留空数组

对话：
用户: {user_msg}
AI: {ai_msg}"""


class MemoryBank:
    """记忆银行 —— 存/取/判断长期记忆"""

    def __init__(self, filepath: str = MEMORY_FILE):
        self.filepath = filepath
        self.memories: list[dict] = []
        self._load()

    # ── 存与取（硬盘读写）──
    def _load(self):
        os.makedirs(DATA_DIR, exist_ok=True)
        if os.path.exists(self.filepath):
            with open(self.filepath, "r", encoding="utf-8") as f:
                self.memories = json.load(f)

    def _save(self):
        os.makedirs(DATA_DIR, exist_ok=True)
        with open(self.filepath, "w", encoding="utf-8") as f:
            json.dump(self.memories, f, ensure_ascii=False, indent=2)

    # ── 判断：这段对话值得记吗？──
    def judge(self, user_msg: str, ai_msg: str) -> dict:
        """让 LLM 判断是否更新记忆，返回 {"action": ..., "content": ...}"""
        prompt = JUDGE_PROMPT.format(user_msg=user_msg[:2000], ai_msg=ai_msg[:2000])
        try:
            result = llm.chat_simple(prompt, temperature=0.1)
            result = result.strip()
            # 去掉 LLM 可能包在结果外面的 ```json 标记
            if result.startswith("```json"):
                result = result[7:]
            if result.startswith("```"):
                result = result[3:]
            if result.endswith("```"):
                result = result[:-3]
            return json.loads(result.strip())
        except Exception as e:
            return {"action": "skip", "reason": f"判断失败: {e}"}

    # ── 执行：按 action 更新记忆 ──
    def apply(self, decision: dict) -> dict:
        """按 action 执行记忆更新，返回动作描述"""
        action = decision.get("action", "skip")
        content = (decision.get("content") or "").strip()

        if action == "skip" or not content:
            return {"action": "skipped"}

        now = datetime.now().isoformat()[:19]

        # 简单去重：如果已有相似记忆，就覆盖更新（等价于 update）
        for m in self.memories:
            if self._similar(content, m["content"]):
                m["content"] = content
                m["tags"] = decision.get("tags", [])
                m["updated_at"] = now
                self._save()
                self._sync_to_kb(content)
                return {"action": "updated", "content": content}

        # 否则新增一条（create）
        self.memories.append({
            "id": len(self.memories) + 1,
            "content": content,
            "tags": decision.get("tags", []),
            "created_at": now,
            "updated_at": now,
        })
        self._save()
        self._sync_to_kb(content)
        return {"action": "created", "content": content}

    def _sync_to_kb(self, content: str):
        """新记忆同步进知识库（RAG）—— 记忆和知识库共享，下次能检索到"""
        try:
            kb.add_text(content, source="memory")
        except Exception as e:
            print(f"⚠️ 记忆同步知识库失败：{e}")

    def _similar(self, a: str, b: str) -> bool:
        """简单相似判断：两个文本的字符重合比例超过 60% 就认为相似"""
        set_a, set_b = set(a), set(b)
        if not set_a or not set_b:
            return False
        overlap = len(set_a & set_b)
        return overlap / min(len(set_a), len(set_b)) > 0.6

    # ── 查询 ──
    def all(self) -> list[dict]:
        return self.memories

    def get_interest_tags(self) -> list:
        """从所有记忆里收集兴趣标签（去重、保序）"""
        tags = []
        for m in self.memories:
            for t in m.get("tags", []):
                t = (t or "").strip()
                if t and t not in tags:
                    tags.append(t)
        return tags

    def top_interests(self, limit: int = 3) -> list:
        """统计标签出现次数，返回用户最关心的兴趣 Top-N（没有标签时返回空列表）"""
        counter = {}
        for m in self.memories:
            for t in m.get("tags", []):
                t = (t or "").strip()
                if t:
                    counter[t] = counter.get(t, 0) + 1
        ranked = sorted(counter.items(), key=lambda x: -x[1])
        return [t for t, _ in ranked[:limit]]

    def get_summary(self) -> str:
        """把记忆汇总成一段文字，注入系统提示词用"""
        if not self.memories:
            return "（还没有关于用户的记忆）"
        lines = [f"- {m['content']}" for m in self.memories[-20:]]
        return "\n".join(lines)

    def clear(self):
        self.memories = []
        self._save()


# 全局实例（整个程序共用一个记忆库）
memory = MemoryBank()
