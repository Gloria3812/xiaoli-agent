"""
LLM 调用模块 —— 封装 DeepSeek API（OpenAI 兼容格式）
对上层（core.py）只暴露两个方法：
    chat(...)    非流式，一次拿回完整回复（判断"要不要调用工具"用）
    stream(...)  流式，逐块产出 token（最终回复实时打字用）

为什么能用 OpenAI 的官方 SDK 调 DeepSeek？
因为 DeepSeek 的接口格式和 OpenAI 完全一样，只要把 base_url 指向
DeepSeek 的地址、填上 DeepSeek 的钥匙，同一套代码就能通用。
"""

from openai import OpenAI

from .config import DS_API_KEY, DS_BASE_URL, DS_MODEL


class LLM:
    def __init__(self, api_key=DS_API_KEY, base_url=DS_BASE_URL, model=DS_MODEL):
        self.model = model
        # 是否真的配置了 Key：没有 Key 的账号在聊天入口会被拦下并提示去配置
        self.has_key = bool((api_key or "").strip())
        # 用 OpenAI 官方 SDK 的客户端，但地址指向 DeepSeek。
        # 允许没有服务器级 key：用户可以在设置里填自己的，占位串只为让 SDK 能初始化。
        self.client = OpenAI(api_key=api_key or "sk-not-configured", base_url=base_url)

    def chat(self, messages: list, tools: list = None, temperature: float = 0.7):
        """非流式调用：一次拿回完整回复。

        返回的是 OpenAI 格式的 message 对象，里面可能有 content 或 tool_calls。
        ReAct 循环靠它判断：模型到底是想直接回答，还是想先调工具。
        """
        kwargs = dict(model=self.model, messages=messages, temperature=temperature)
        if tools:
            kwargs["tools"] = tools
        resp = self.client.chat.completions.create(**kwargs)
        return resp.choices[0].message

    def chat_simple(self, prompt: str, temperature: float = 0.3) -> str:
        """简单调用：给一句 prompt，返回纯文本回复。

        给 memory.py / todo.py 这类"内部判断"用——它们只需要问模型
        一个问题（"这段话要不要记？"），拿回一段文本，不需要工具。
        """
        msg = self.chat([{"role": "user", "content": prompt}], temperature=temperature)
        return msg.content or ""

    def stream(self, messages: list, tools: list = None, temperature: float = 0.7):
        """流式调用：逐个 token 产出，返回一个生成器。

        每一项是一个 dict，只有两种：
            {"type": "text", "content": "..."}      —— 一段正文
            {"type": "tool_delta", ...}             —— 工具调用的增量片段

        注意：流式时，工具调用的参数是"一段一段"发来的（像拼图），
        这里先把碎片原样交给 core.py 去拼接，本模块不负责拼。
        """
        kwargs = dict(model=self.model, messages=messages, temperature=temperature, stream=True)
        if tools:
            kwargs["tools"] = tools

        stream = self.client.chat.completions.create(**kwargs)
        for chunk in stream:
            if not chunk.choices:
                continue
            delta = chunk.choices[0].delta
            if delta is None:
                continue
            if delta.content:
                yield {"type": "text", "content": delta.content}
            if delta.tool_calls:
                for tc in delta.tool_calls:
                    yield {
                        "type": "tool_delta",
                        "index": tc.index,
                        "id": tc.id or "",
                        "name": (tc.function.name or "") if tc.function else "",
                        "arguments": (tc.function.arguments or "") if tc.function else "",
                    }


# 全局单例：整个程序共用一个 LLM 客户端（不用反复创建连接）
llm = LLM()
