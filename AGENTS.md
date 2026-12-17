# AGENTS.md — 给接手小璃项目的编码 Agent（Codex）

本文件是仓库级的精简交接说明。完整的线上/运维/个人环境信息在仓库外的私有交接文档里，需要时向用户询问；不要在公开仓库里补充服务器地址、账号、密钥。

## 项目一句话

小璃（Xiao Li）是一个可自托管的个人 AI 伙伴：`index.html` 单页玻璃拟态前端 + FastAPI 后端（`backend/main.py`）+ 自研 ReAct Agent（`backend/agent/`）+ 多用户隔离（`backend/multiuser.py`）。

## 硬性约束（违反会出事故）

1. **不要改模型与人设**：不要动 `agent/config.py` 的 `DS_MODEL` / `DS_BASE_URL` / `DS_API_KEY` 默认逻辑、`agent/llm.py` 的模型调用通道、`SYSTEM_PROMPT` 中的人格设定。除非用户明确要求。
2. **不要提交或回显密钥与真实数据**：`.env`、`backend/data/`、`backend/knowledge/`、`custom-themes/`、`music/`、日志均已被 `.gitignore` 排除，不要强制加入，不要把 API Key / SMTP 授权码 / 密码写进代码、文档、回复或测试输出。
3. **不要在服务器直接改代码**（线上会自动 `git reset --hard`）；所有改动走 git 提交。
4. **不要污染真实用户数据**：测试用 `tempfile.mkdtemp()` + 临时 `UserManager`/`UserContext`，或用临时拷贝起 8001 端口的临时服务；不要拿 `backend/data/users` 做试验。
5. **不要擅自 commit / push / 截图**：按批次开发，测通后提醒用户；用户说“推”再提交并推送**两个**远程（`origin` 与 `gitee` 都是 `main`）。未经允许不截用户桌面。
6. **Python 3.10 兼容**：线上是 Python 3.10；新代码不要用 3.11+ 专属语法/标准库。
7. **保留用户已确认的界面决定**：
   - 移动端必须保留桌面全部效果（字体、毛玻璃、WebGL 液态封面），不要做“低端机降级”；
   - 对话流顶部是干净截断，没有渐隐（`threadTopFade` 已删除，别加回）；
   - 主题只有 `rose`（冰点玫瑰）与 `gleam`（浮光游鳞）两套内置，**新用户默认 `gleam`**；入场液态图只 `loadImage` 一次（`__introSrc`），不要恢复“先加载玫瑰再切 gleam”；
   - 「外观与主题」是 Settings 独立子页面（`appearance-open`），不要再塞回通用设置网格；「功能配置」是 `config-open` 子页面；
   - 主题行材质复用 Personal 卡片毛玻璃；Expand Card 交互不要退回旧卡片。

## 运行与验证

```bash
# 本地启动（在 backend 目录；Windows 用 py -3，Linux/服务器用 venv 的 python）
py -3 -m uvicorn main:app --host 0.0.0.0 --port 8000     # 默认 http://127.0.0.1:8000
# 语法检查
py -3 -m py_compile main.py multiuser.py agent/*.py
```

- 前端是无构建的单文件 `index.html`（内联 CSS/JS）；改完用无头 Chrome + CDP 检查控制台异常和截图。已知 `vendor/liquid1.js` 有一条无害的 `Uncaught (in promise) #<Event>`。
- 没有自动测试套件；后端逻辑用临时目录脚本验证，接口用临时服务 + 临时账号验证，前端用无头浏览器验证。
- 接口契约：`/api/chat` 是 SSE，帧格式 `data: <json>\n\n`，事件 `thinking` / `delta` / `tool_start` / `tool` / `done` / `error`；失败时返回非 2xx JSON `{error}`。不要改帧格式与事件名。
- 推送后在 2–3 分钟内确认线上已更新再汇报；重启会有约 90 秒空窗。

## 架构要点

- `backend/main.py`：全部路由、`_bind_globals` / `_unbind_globals`、`require_ctx`、`_compose_system`、`_push_loop`、`_run_todo_reminders`、`_run_push`。
- `backend/multiuser.py`：`UserManager`（`users.json`，PBKDF2 密码哈希，token Cookie `xl_auth`）、`UserContext`（每用户设置/目录/LLM/记忆/会话/工作区）、`bind_user`、`clean_workspace_name`、`UserContext.set_workspace_name`。
- `backend/agent/`：旧 agent 包，大量模块级全局状态。**所有用到这些全局的请求必须经过 `require_ctx`（或 `with bind_user(ctx):`）**，否则会读写错用户/默认目录。新增每用户状态时，同时改 `UserContext`、`_bind_globals` 的 `saved` 与 `_unbind_globals` 的恢复。
- 数据：`backend/data/users.json`（账号 + tokens）；每用户 `backend/data/users/<uid>/` 下有 `sessions.json`、`memory.json`、`todos.json`、`settings.json`、`profile.json`、`persona.json`、`understanding.json`、`emotion.json`、`interest_map.json`、`notifications.json`、`watch.json`、`uploads/`、`knowledge/`、工作区目录（默认 `默认/`）。全局共享：`backend/data/themes.json`（自定义主题）、`backend/data/push_state.json`、`custom-themes/`、`music/`。
- `settings.json` 字段：`api_key` / `api_base` / `api_model`、`workspace_name`、`email` / `smtp_sender` / `smtp_host` / `smtp_port` / `smtp_auth_code` 等。

## 近期已实现的三块行为（改相关代码前先看）

1. **邀请码与 API 归属**（`UserManager.register`、`UserContext.__init__`、`/api/chat`、`/api/api-settings`、`/api/api-test`、`/api/me`）：
   - 邀请码选填。第一个账号总 `api_granted=True`；之后填对 `XIAOLI_INVITE_CODE` → `True`；留空 → `False`；填错 → 400 报错。
   - 旧账号缺 `api_granted` 字段时自动迁移为 `True`。
   - 生效 Key = 自己的 `settings.api_key`，否则 `api_granted ? DEEPSEEK_API_KEY(服务器 .env) : 空`；无 Key 时 `/api/chat` 400 提示配置，`_analyze_understanding/_analyze_emotion` 直接返回缓存。
2. **工作区**（`UserContext.workspace_dir`、`multiuser.bind_user`、`main._bind_globals`、`main._compose_system`、`agent/tools.py` 的 `_safe_path`、`/api/workspace*`、`index.html` 末尾工作区面板脚本）：
   - 文件工具 `create_file/read_file/list_files` 只能读写用户工作区（`tools.DATA_DIR` 在绑定时被改成 `ctx.workspace_dir`，`tools.WORKSPACE_NAME` 写入提示词）。
   - 工作区名 1–24 字符，仅中文/字母/数字/空格/`- _ ·`/括号，禁用 `uploads/knowledge/con/prn/aux/nul`；改名时若新目录不存在则把当前目录 rename 过去，存在则切换。
   - 工作区在“运行后端的那台机器”上（线上=服务器），不是用户电脑任意文件夹。上线前生成的旧文件留在 `ctx.dir` 根目录，尚未迁移。
3. **主题**（`index.html` 顶部主题脚本 + `vendor/liquid1.js` 调用处 + `applyTheme`）：
   - 默认 `gleam`（`<html data-theme="gleam">`）；`applyTheme` 仅 `rose` 保持 `rose`，其余归一为 `gleam`；`localStorage['xl-theme']`。
   - 自定义主题 `custom:<id>` + `xl-custom-theme` + 服务端 `/api/themes`。

## 已知坑

- `require_ctx` 在文件前部定义但引用后面的 `_request_lock`，运行时解析，别随意挪动；`_bind_globals`/`_unbind_globals` 必须成对恢复。
- Settings 通知开关（`data-nk`）只写 localStorage，后端推送不读取；要真正生效需持久化到每用户设置并在 `_run_push` / `_run_todo_reminders` 判断。
- `DEPLOY.md` 的 Docker 说明不是实际线上部署方式（线上是 systemd + venv）；线上信息见私有交接文档。
- 本仓库没有 HTTPS/域名；Cookie 目前 `Secure` 关闭（`XIAOLI_SECURE_COOKIE=1` 可开）。
- Windows 上 `load_dotenv` 不覆盖已有环境变量，shell 里的 `DEEPSEEK_API_KEY` 可能盖过 `.env`。
- 静态资源无 hash，改 `index.html` 后要强刷缓存；玫瑰图片 URL 带 `?v=2`。
