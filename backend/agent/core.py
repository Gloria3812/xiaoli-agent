"""
Agent 核心 —— ReAct 循环 + 流式输出
这是整个项目的"大脑"：把 LLM、工具、消息历史串起来。

ReAct 循环长这样（像人干活：想一步 → 做一步 → 看看结果 → 再想）：
    用户消息 → 调 LLM（带上工具说明书）
      → 模型说"我要调工具" → 执行工具 → 把结果当 tool 消息塞回去
      → 再调 LLM（它看到结果后，可能继续调工具，也可能直接回答）
      → 最多循环 MAX_ITERATIONS 轮
      → 输出最终回复

对外只暴露一个核心方法 chat_stream()，它是个生成器，
一路 yield 五种事件给前端（SSE）：
    {"type": "thinking"}                   小璃开始思考（气泡里出现"正在思考…"）
    {"type": "text", "content": "..."}    流式文本
    {"type": "tool_call", "tool": ..., "args": ...}    模型要调哪个工具
    {"type": "tool_result", "tool": ..., "result": ...} 工具执行结果
    {"type": "done"}                       结束
"""

import json
import sys
import threading
from datetime import datetime

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from .config import SYSTEM_PROMPT, MAX_ITERATIONS
from .llm import llm as default_llm
from .tools import TOOL_DEFS, TOOL_MAP
from .memory import memory as default_memory
from .rag import kb
from .todo import detect_todos


class PersonalAgent:
    """个人 AI 助手"""

    def __init__(self, llm_client=None, memory_bank=None):
        self.llm = llm_client or default_llm
        self.memory = memory_bank or default_memory
        self.tools = TOOL_DEFS
        self.tool_map = TOOL_MAP
        self.max_iterations = MAX_ITERATIONS

        # 启动时加载知识库（knowledge/ 目录下的 .txt）
        if not kb.chunks:
            kb.auto_load()

        self.messages: list[dict] = []
        self._init_messages()

    # ============================================================
    # 消息管理
    # ============================================================
    def _build_system(self) -> str:
        """拼系统提示词：人设 + 当前时间 + 知识库状态 + 用户记忆摘要

        把这些"背景信息"塞进系统提示词，就是"人格 + 能力"生效的关键：
        助手一开场就知道"现在几点、知识库有什么、我记得你什么"。
        """
        memory_summary = self.memory.get_summary()
        kb_status = kb.status()

        return f"""{SYSTEM_PROMPT}

⏰ 当前时间：{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}（以此为准；历史消息里的时间都已过期，不要引用）

📚 知识库状态：{kb_status}

🧠 你对用户的长期记忆（如果里面有相关信息，回答时可以自然地用上；没有就忽略）：
{memory_summary}"""

    def _init_messages(self):
        """初始化消息列表（只留系统提示词）"""
        self.messages = [{"role": "system", "content": self._build_system()}]

    def _refresh_system(self):
        """每轮对话前刷新系统提示词里的时间与记忆摘要（切回旧会话也不怕过期）"""
        if self.messages and self.messages[0]["role"] == "system":
            self.messages[0]["content"] = self._build_system()

    def new_session(self):
        """开始新会话（清空历史，只留系统提示词）"""
        self._init_messages()

    def serialize(self) -> dict:
        """把当前消息历史打包（用于多会话持久化）"""
        return {"messages": self.messages}

    def load(self, messages: list[dict]):
        """把某个会话的消息历史整套塞回来（用于切会话时恢复历史）"""
        if messages:
            self.messages = messages
        else:
            self._init_messages()

    # ============================================================
    # 工具执行
    # ============================================================
    def _execute_tool(self, name: str, args: dict) -> str:
        """执行单个工具调用，出错时返回错误信息而不是让程序崩溃"""
        func = self.tool_map.get(name)
        if not func:
            return f"未知工具：{name}"
        try:
            return func(**args)
        except Exception as e:
            return f"工具执行失败：{e}"

    # ============================================================
    # 流式对话（主入口）
    # ============================================================
    def chat_stream(self, user_input: str):
        """处理一条用户消息，流式 yield SSE 事件"""
        self._refresh_system()   # 刷新时间 + 记忆摘要，保证系统提示词不过期
        self.messages.append({"role": "user", "content": user_input})

        # 立刻告诉前端"小璃开始思考了"——否则调工具那一轮前端一片空白，
        # 用户会觉得"卡住/一股脑"，其实模型正在后台决定要不要用工具。
        yield {"type": "thinking"}

        full_reply = ""

        for iteration in range(1, self.max_iterations + 1):
            # ── 第 1 步：流式调用 LLM，收集"正文"和"工具调用" ──
            content_parts = []
            tool_calls = {}   # index -> {"id","name","arguments"}，边收边拼

            for ev in self.llm.stream(self.messages, tools=self.tools):
                if ev["type"] == "text":
                    content_parts.append(ev["content"])
                    yield ev   # 正文直接实时转发给前端
                elif ev["type"] == "tool_delta":
                    # 工具调用的参数是"碎片"，按 index 拼成完整的一个
                    i = ev["index"]
                    tc = tool_calls.setdefault(i, {"id": "", "name": "", "arguments": ""})
                    if ev["id"]:
                        tc["id"] = ev["id"]
                    if ev["name"]:
                        tc["name"] += ev["name"]
                    if ev["arguments"]:
                        tc["arguments"] += ev["arguments"]

            content = "".join(content_parts)

            # ── 第 2 步：如果模型要调工具 → 执行，把结果塞回去，进入下一轮 ──
            if tool_calls:
                tc_list = [tool_calls[i] for i in sorted(tool_calls)]

                # 把模型的"我要调工具"这条消息原样记进历史
                self.messages.append({
                    "role": "assistant",
                    "content": content or None,
                    "tool_calls": [{
                        "id": tc["id"],
                        "type": "function",
                        "function": {"name": tc["name"], "arguments": tc["arguments"]},
                    } for tc in tc_list],
                })

                # 逐个执行工具，并把结果以 tool 消息塞回历史
                for tc in tc_list:
                    name = tc["name"]
                    args = json.loads(tc["arguments"] or "{}")

                    yield {"type": "tool_call", "tool": name, "args": args}

                    result = self._execute_tool(name, args)
                    yield {"type": "tool_result", "tool": name, "result": result[:500]}

                    self.messages.append({
                        "role": "tool",
                        "tool_call_id": tc["id"],
                        "content": result,
                    })
                continue   # 这一轮结束了，回到循环开头，再问一次 LLM

            # ── 第 3 步：没有工具调用 → 就是最终回复，结束 ──
            self.messages.append({"role": "assistant", "content": content})
            if not content:
                yield {"type": "text", "content": "（我没有生成内容）"}
            full_reply = content
            break

        # ── 先发 done 解锁前端，后处理挪到后台线程 ──
        # 记忆判断 + 待办检测会额外调 1~2 次 LLM。之前放在 done 之前，
        # 答案已经出来却还要干等，前端一直锁着。现在先让用户看到答案，
        # 这些"人格动作"在后台慢慢跑，不挡下一轮对话。
        yield {"type": "done"}

        if full_reply:
            # 多用户：后处理必须在当前用户的绑定作用域内完成，
            # 所以这里同步执行（前端已经收到 done，不会多等）。
            self._post_process(user_input, full_reply)

    # ============================================================
    # 后处理：记忆判断 + 待办检测
    # ============================================================
    def _post_process(self, user_input: str, ai_reply: str):
        """每次对话结束后：判断要不要更新记忆、有没有新的待办。

        注意：这里会额外调用 1~2 次 LLM（记忆判断 + 待办检测），
        所以会比纯聊天慢一点点，但换来的是"助手记得你、帮你记备忘"。
        """
        # ── 记忆判断 ──
        decision = self.memory.judge(user_input, ai_reply)
        result = self.memory.apply(decision)
        if result["action"] != "skipped":
            print(f"🧠 记忆{result['action']}: {result.get('content', '')[:80]}")

        # ── 待办检测 ──
        from .tools import _load_todos, tool_todo_add
        existing = _load_todos()
        todo_result = detect_todos(user_input, ai_reply, existing)
        if todo_result.get("has_todo"):
            for t in todo_result.get("todos", []):
                msg = tool_todo_add(t["title"], t.get("due", ""))
                print(f"📋 {msg}")
