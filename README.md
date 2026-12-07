# 小璃 · Xiao Li

[English](README.en.md) | 中文

![cover](docs/cover.jpg)

一个可自托管的个人 AI 伙伴：玻璃拟态界面、流式对话、长期记忆、工具调用，以及多用户数据隔离。

> 个人项目，用于探索 Agent 架构、流式交互与产品设计。仓库不包含任何真实数据或 API Key。

## 功能

- **流式对话**：FastAPI + SSE，逐字输出，并展示 ReAct 过程（思考 / 工具调用 / 工具结果）。
- **Agent 大脑**：工具调用循环，支持联网搜索、网页抓取、天气、文件读写、知识库和待办工具。
- **长期记忆**：每轮对话后由模型判断是否值得记住，写入该用户的记忆库；下一轮把记忆摘要注入系统提示词。
- **RAG 知识库**：每个用户独立的文本知识目录，分块和向量化检索（Embedding 不可用时自动降级为关键词搜索）。
- **产品界面**：今日待办、资讯栏、按天会话与日历回溯、音乐播放器、Personal 数据面板。
- **用户理解**：从长期记忆与聊天记录整理 9 个维度（基础属性、语言沟通、情绪心理、审美偏好、社交关系、学习工作、行为节律、脆弱角落、与小璃相处），给出每个维度的证据与缺口。
- **情绪气象站**：最近 7 天每天的情绪打分，以及一段具体、温柔的观察。
- **兴趣宇宙**：自由标签映射到 10 个兴趣大类，按 90 天半衰期衰减加权，并按阈值筛选活跃领域。
- **主题系统**：2 个内置主题（冰点玫瑰、浮光游鳞）+ 用户自建主题（入场图 + 主界面图）。
- **多用户（第一阶段）**：注册/登录、PBKDF2 密码哈希、HttpOnly 会话 Cookie，以及按用户完全隔离的数据目录；每个用户可以配置自己的 API Key 和 SMTP 邮箱。

## 架构

```text
浏览器（原生 JS 单页，玻璃拟态界面）
        │  SSE / REST
        ▼
FastAPI 后端（backend/main.py）
        │
        ├── 登录态 + 每用户上下文（backend/multiuser.py）
        │      ├── data/users/<uid>/sessions.json
        │      ├── data/users/<uid>/memory.json
        │      ├── data/users/<uid>/todos.json
        │      ├── data/users/<uid>/settings.json   （API Key / SMTP）
        │      ├── data/users/<uid>/uploads/
        │      └── data/users/<uid>/knowledge/
        │
        └── agent 包（backend/agent/）
               ├── core.py      ReAct 循环 + 流式输出
               ├── llm.py       OpenAI 兼容客户端
               ├── memory.py    长期记忆
               ├── rag.py       知识库 / Embedding
               ├── tools.py     工具实现
               ├── sessions.py  会话存储
               └── scheduler.py / pusher.py / watch.py（第二阶段）
```

## 快速开始

环境要求：Python 3.10+。

```bash
git clone https://github.com/Gloria3812/xiaoli-agent.git
cd xiaoli-agent
python -m venv .venv
# Windows: .venv\Scripts\activate
source .venv/bin/activate
pip install -r requirements.txt

cp backend/.env.example backend/.env   # 可选：服务器级兜底 Key

cd backend
python -m uvicorn main:app --host 127.0.0.1 --port 8000
```

打开 <http://127.0.0.1:8000>。

1. 在开屏点「登录 / 注册」，注册第一个账号；
2. 进 **Settings → 功能配置**，填写接口地址、模型名和 API Key（任何 OpenAI 兼容服务都可以）；
3. 开始对话。

> 仓库不带演示账号，也不带任何预置个人数据；第一个账号是空的工作区。

## 配置

- **服务器级兜底**：把 `backend/.env.example` 复制为 `backend/.env`，按需填 `DEEPSEEK_API_KEY` / `ZHIPU_API_KEY` / `TAVILY_API_KEY`。
- **每用户配置**：API Key、接口地址、模型名按用户保存，可在「功能配置」里修改；SMTP 邮箱也在同一页。
- **主题图片**：`img/` 里已放好占位图，换成自己的图片（文件名不变）或在开屏添加自定义主题即可。
- **音乐**：播放器读取项目根目录的 `music/`。请自行放入音频文件，该目录不会进仓库。

## 数据与隐私

- 所有数据保存在本地 `backend/data/users/<uid>/`。
- `backend/data/`、`backend/knowledge/`、`.env`、`music/`、`custom-themes/` 和日志都已被 `.gitignore` 排除。
- 密码使用 PBKDF2-HMAC-SHA256（20 万次迭代）哈希；会话 Cookie 为 HttpOnly、SameSite=Lax。
- **不要在没有 HTTPS 和反向代理的情况下把服务直接暴露到公网。** 当前 Cookie 未开启 Secure，也没有找回密码、邮箱验证和登录限流。

## 已知限制（第一阶段）

- 所有登录用户的请求和对话是**全局串行**的：底层的 agent 包大量依赖模块级全局状态，所以并发用户会排队，但不会串数据。
- 后台推送（每日资讯 / 晚安）与关键词监控已关闭；它们原本是全局的，会跨用户泄漏，按用户重建属于第二阶段。
- 音乐和自定义主题仍为全局共享；界面上的偏好 chip / 功能开关保存在浏览器 localStorage，不跟账号走。
- 前端仍是一个较大的单文件 `index.html`；拆分 CSS/JS 是后续计划。

## 素材与许可

- 代码：MIT（见 `LICENSE`）。
- Font Awesome 图标：[Font Awesome Free](https://fontawesome.com/)，CC BY 4.0。
- `fonts/` 下的字体由项目作者持有商用授权。
- 主题/占位图片已获项目作者授权使用；如需再分发，请自行替换。
- 请不要提交你没有再分发授权的第三方音乐、壁纸或字体。

## 致谢

使用 FastAPI、OpenAI 兼容接口，以及大量围绕流式交互、玻璃材质和 Agent 记忆设计的迭代完成。
