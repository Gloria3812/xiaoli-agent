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
from . import runtime


class PersonalAgent:
    """个人 AI 助手"""

    def __init__(self, llm_client=None, memory_bank=None, knowledge=None):
        self.llm = llm_client or default_llm
        self.memory = memory_bank or default_memory
        self.tools = TOOL_DEFS
        self.tool_map = TOOL_MAP
        self.max_iterations = MAX_ITERATIONS

        self.knowledge = knowledge or kb
        self.system_text = None
        self.stopped = None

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
        kb_status = self.knowledge.status()

        return f"""{self.system_text or SYSTEM_PROMPT}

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
            return f"工具执行失败（{type(e).__name__}），请检查输入或稍后重试"

    # ============================================================
    # 流式对话（主入口）
    # ============================================================
    def _model_input(self, budget=64000, tool_limit=8000):
        """只裁剪请求副本，按完整用户轮次保留历史与工具调用配对。预算单位为字符。"""
        system = self.messages[0]
        turns = []
        for message in self.messages[1:]:
            if message["role"] == "user":
                turns.append([])
            if not turns:
                continue
            if message["role"] == "tool" and len(message["content"]) > tool_limit:
                message = dict(message, content=message["content"][:tool_limit] + "…（工具内容已截短）")
            turns[-1].append(message)
        remaining = budget - len(system["content"])
        selected = []
        for turn in reversed(turns):
            size = len(json.dumps(turn, ensure_ascii=False))
            if size > remaining and selected:
                break
            selected.append(turn)
            remaining -= size
        # 当前问题、附件和系统设定完整保留，不截断函数参数。
        result = [system] + [m for turn in reversed(selected) for m in turn]
        runtime.count("chat_input_chars", budget - remaining)
        return result

    def _generate(self, client):
        with runtime.call("chat"):
            yield from client.stream(self._model_input(), tools=self.tools)

    def chat_stream(self, user_input: str):
        """处理一条用户消息，流式 yield SSE 事件"""
        client = self.llm
        revision = self.memory.revision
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

            for ev in self._generate(client):
                if self.stopped and self.stopped.is_set():
                    return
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
                    if self.stopped and self.stopped.is_set():
                        return

                    yield {"type": "tool_call", "tool": name, "args": args}

                    result = self._execute_tool(name, args)
                    runtime.count("tool_output_chars", len(result))

                    self.messages.append({
                        "role": "tool",
                        "tool_call_id": tc["id"],
                        "content": result,
                    })
                    yield {"type": "tool_result", "tool": name, "result": result[:500]}
                continue   # 这一轮结束了，回到循环开头，再问一次 LLM

            # ── 第 3 步：没有工具调用 → 就是最终回复，结束 ──
            if not content:
                content = "（我没有生成内容）"
                yield {"type": "text", "content": content}
            self.messages.append({"role": "assistant", "content": content})
            full_reply = content
            break

        else:
            raise RuntimeError("tool iteration limit")
        # 网站在发送完成事件前原子提交回复与提取任务。独立命令行沿用原逻辑。
        yield {"type": "done"}
        if full_reply and runtime.current_user.get() is None:
            self._post_process(user_input, full_reply, revision)

    # ============================================================
    # 后处理：记忆判断 + 待办检测
    # ============================================================
    def _post_process(self, user_input: str, ai_reply: str, revision=None):
        """每次对话结束后：判断要不要更新记忆、有没有新的待办。

        注意：这里会额外调用 1~2 次 LLM（记忆判断 + 待办检测），
        所以会比纯聊天慢一点点，但换来的是"助手记得你、帮你记备忘"。
        """
        # ── 记忆判断 ──
        decision = self.memory.judge(user_input, ai_reply)
        self.memory.apply(decision, expected_revision=revision)

        # ── 待办检测 ──
        from .tools import _load_todos, tool_todo_add
        existing = _load_todos()
        todo_result = detect_todos(user_input, ai_reply, existing)
        if todo_result.get("has_todo"):
            for t in todo_result.get("todos", []):
                tool_todo_add(t["title"], t.get("due", ""))
