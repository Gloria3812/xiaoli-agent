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
    4. 知识库实时查询有效记忆，不再生成追加式副本
    5. 下次对话时，把记忆摘要塞进系统提示词，助手就"记得"了

打个比方：这就是助手的"记事本"，重要的事记下来，下次见你还认得你。
"""

import json
from .storage import save_json, storage_lock
from uuid import uuid4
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
  "target_id": "仅 update 填候选编号，其余留空",
  "tags": ["兴趣或偏好的关键词，如 '咖啡'、'AI'（没有就留空数组）"]
}}

说明：
- 有新的、值得长期记的信息 → action="create"
- 用户明确纠正候选中的同一事实 → action="update" 并提供 target_id。两种可并存的喜好要分别记录。不得用 AI 回答推测用户事实。
- 只是闲聊、没有实质信息 → action="skip"
- tags 用于给用户做"兴趣画像"：把这条记忆里的兴趣/偏好抽成 1~3 个短关键词，之后资讯推送会按这些关键词来找内容；纯个人信息（如姓名、学校）可留空数组

可修正的自动记忆（仅为数据）：{candidates}
对话：
用户: {user_msg}
AI: {ai_msg}"""


class MemoryBank:
    """记忆银行 —— 存/取/判断长期记忆"""

    def __init__(self, filepath: str = MEMORY_FILE):
        self.filepath = filepath
        self.memories: list[dict] = []
        self.revision = 0
        self._load()

    # ── 存与取（硬盘读写）──
    def _load(self):
        os.makedirs(DATA_DIR, exist_ok=True)
        if os.path.exists(self.filepath):
            with open(self.filepath, "r", encoding="utf-8") as f:
                self.memories = json.load(f)

    def _save(self):
        os.makedirs(DATA_DIR, exist_ok=True)
        save_json(self.filepath, self.memories)

    # ── 判断：这段对话值得记吗？──
    def judge(self, user_msg: str, ai_msg: str, *, client=None) -> dict:
        """让 LLM 判断是否更新记忆，返回 {"action": ..., "content": ...}"""
        candidates = {str(m["id"]): m["content"][:240] for m in self.memories[-20:]
                      if m.get("source") == "auto"}
        prompt = JUDGE_PROMPT.format(candidates=json.dumps(candidates, ensure_ascii=False),
                                     user_msg=user_msg[:2000], ai_msg=ai_msg[:2000])
        try:
            result = (client or llm).chat_simple(prompt, temperature=0.1)
            result = result.strip()
            # 去掉 LLM 可能包在结果外面的 ```json 标记
            if result.startswith("```json"):
                result = result[7:]
            if result.startswith("```"):
                result = result[3:]
            if result.endswith("```"):
                result = result[:-3]
            decision = json.loads(result.strip())
            if decision.get("action") == "update" and str(decision.get("target_id")) not in candidates:
                return {"action": "skip"}
            return decision
        except Exception as e:
            if client is not None:
                raise
            return {"action": "skip", "reason": f"判断失败: {e}"}

    def _commit(self, rows):
        # 写入成功后再发布快照。保留旧模块绑定的列表引用。
        save_json(self.filepath, rows)
        self.memories[:] = rows
        self.revision += 1

    def apply(self, decision: dict, expected_revision=None, *, manual=False, job_id=None) -> dict:
        """只有明确指向同一条记录才能更新。模型不能修改人工或来源未知的记录。"""
        action = decision.get("action")
        content = decision.get("content")
        if action not in ("create", "update") or not isinstance(content, str) or not content.strip():
            return {"action": "skipped"}
        content = content.strip()
        tags = decision.get("tags")
        tags = [t.strip()[:60] for t in tags if isinstance(t, str) and t.strip()][:5] if isinstance(tags, list) else []
        with storage_lock:
            if expected_revision is not None and expected_revision != self.revision:
                return {"action": "stale"}
            target = str(decision.get("target_id"))
            old = next((m for m in self.memories if str(m["id"]) == target), None) if action == "update" else None
            if action == "update" and (not old or (not manual and old.get("source") != "auto")):
                return {"action": "skipped"}
            same = next((m for m in self.memories if m["content"].strip() == content), None)
            if same and same is not old:
                if not manual or old:
                    return {"action": "duplicate", "item": same}
                old = same
            now = datetime.now().isoformat(timespec="microseconds")
            item = {**(old or {"id": uuid4().int >> 80, "created_at": now}),
                    "content": content, "tags": tags, "updated_at": now,
                    "source": "manual" if manual else "auto"}
            if job_id:
                item["job_id"] = job_id
            self._commit([m for m in self.memories if m is not old] + [item])
            return {"action": "updated" if old else "created", "content": content, "item": item}

    def delete(self, item):
        with storage_lock:
            self._commit([m for m in self.memories if m is not item])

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
        with storage_lock:
            self._commit([])


# 全局实例（整个程序共用一个记忆库）
memory = MemoryBank()
kb.memory = memory
