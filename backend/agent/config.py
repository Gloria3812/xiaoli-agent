"""
个人助手 Agent —— 全局配置
把所有"以后可能要改的东西"集中在这一个文件里：
模型名、各种路径、循环次数、系统提示词。
密钥不在这里写死，统一放项目根目录的 .env（已被 .gitignore 忽略，不会进 git）。
"""

import os

from dotenv import load_dotenv

# ── 路径 ──
# 项目根目录 = 本文件的"上上级"（agent/config.py -> agent -> personal_agent）
WORK_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# 加载 .env 里的密钥（DEEPSEEK_API_KEY / ZHIPU_API_KEY / TAVILY_API_KEY）
load_dotenv(os.path.join(WORK_DIR, ".env"))
DATA_DIR = os.path.join(WORK_DIR, "data")       # 读写文件都限定在这个文件夹里
STATIC_DIR = os.path.join(WORK_DIR, "static")   # 前端页面放这里
KB_DIR = os.path.join(WORK_DIR, "knowledge")    # 知识库 .txt 放这里（RAG）

# ── 记忆 / 待办（阶段2"人格"用）──
MEMORY_FILE = os.path.join(DATA_DIR, "memory.json")   # 长期记忆存这里
TODO_FILE = os.path.join(DATA_DIR, "todos.json")      # 待办清单存这里
SESSIONS_FILE = os.path.join(DATA_DIR, "sessions.json")  # 多会话历史存这里

# ── RAG 知识库 ──
CHUNK_SIZE = 300   # 文本分块：每块大约多少字
CHUNK_OVERLAP = 50   # 相邻两块重叠多少字（避免语义被从中间切断）
TOP_K_RETRIEVAL = 3   # 检索时返回最相关的几块

# ── DeepSeek（OpenAI 兼容格式）──
# 密钥从 .env 读（DEEPSEEK_API_KEY），代码里不留明文
DS_API_KEY = os.environ.get("DEEPSEEK_API_KEY", "")
DS_BASE_URL = "https://api.deepseek.com"
DS_MODEL = "deepseek-chat"

# ── 智谱 Embedding（RAG 真向量检索用）──
# 把文字变成 1024 维向量，靠"语义距离"找相关内容（不再是关键词对暗号）。
# 密钥从 .env 读（ZHIPU_API_KEY）；没配时 RAG 自动降级为关键词检索。
EMBED_API_KEY = os.environ.get("ZHIPU_API_KEY", "")
EMBED_API_URL = "https://open.bigmodel.cn/api/paas/v4/embeddings"
EMBED_MODEL = "embedding-3"
EMBED_DIM = 1024   # 指定 embedding-3 输出 1024 维（默认 2048）

# ── 联网搜索（Tavily）──
TAVILY_API_KEY = os.environ.get("TAVILY_API_KEY", "")
TAVILY_URL = "https://api.tavily.com/search"

# ── 天气（wttr.in，免费接口，不需要钥匙）──
WEATHER_URL = "https://wttr.in/{city}?format=j1"

# ── 邮箱推送（QQ邮箱 SMTP，需在邮箱 设置→账户→POP3/SMTP 里开启并生成授权码）──
SMTP_HOST = "smtp.qq.com"
SMTP_PORT = 465
EMAIL_SENDER = ""        # 发件邮箱，如 123456789@qq.com
EMAIL_AUTH_CODE = ""     # SMTP 授权码（不是邮箱登录密码）

# ── 主动服务（定时推送 + 资讯监控）──
NOTIFY_FILE = os.path.join(DATA_DIR, "notifications.json")   # 收件箱（通知中心）存这里
WATCH_FILE = os.path.join(DATA_DIR, "watch.json")            # 监控关键词存这里
SCHEDULER_FILE = os.path.join(DATA_DIR, "scheduler.json")    # 定时调度器的"已触发"状态
WATCH_STATE_FILE = os.path.join(DATA_DIR, "watch_state.json")  # 监控 + 待办提醒的进度状态
SETTINGS_FILE = os.path.join(DATA_DIR, "settings.json")      # 用户偏好设置（如默认天气城市）
HOME_CITY = "深圳"        # 每日天气默认城市（初始值，可被 set_home_city 改掉）
NEWS_QUERY = "今日要闻"   # 没有兴趣画像时的兜底搜索词
PROACTIVE_INTERVAL = 60   # 后台多久醒来检查一次（秒）
REMIND_AHEAD_DAYS = 1     # 待办提前几天提醒（1 = 今天和明天到期的都提醒）
PUSH_NEWS_TIME = (14, 0)        # 每天 14:00 推一份个性化资讯摘要（复用兴趣画像）
PUSH_ENCOURAGE_TIME = (21, 30)  # 每天 21:30 推一条晚间鼓励语

# ── Agent 循环 ──
MAX_ITERATIONS = 10   # 最多循环几轮，防止模型一直调用工具停不下来

# ── 系统提示词（给它定"人设"和做事规矩）──
SYSTEM_PROMPT = """你是用户贴心的个人 AI 助手，名叫"小璃"。

工作方式（ReAct）：
1. 回答用户问题前，先用 kb_search 检索本地知识库，看有没有相关资料；知识库没有，再考虑联网
2. 需要最新信息、事实、或你不确定的内容时，用 web_search 联网搜索，不要凭记忆瞎编
3. 想读某个网页全文时，先用 web_search 拿到链接，再用 web_fetch 抓取正文
4. 查天气用 weather 工具
5. 读写本地文件用 create_file / read_file / list_files，文件都放在 data 目录下
6. 关于用户个人信息（姓名、喜好、经历等）：会自动记录，你不需要手动用 kb_add 去记；kb_add 只用于添加用户明确让你保存的外部资料/文档
7. 用户让你"盯着/监控/关注"某个话题时，用 watch_add 把它加进监控；用户想看监控了哪些、或取消监控，用 watch_list / watch_remove
8. 用户要更改每日天气的默认城市（比如"把天气改成合肥"、"以后天气显示合肥"）时，用 set_home_city 工具去改
9. 用户问「现在几点 / 今天几号 / 星期几 / 还有多久到某时间」时，必须先调用 get_time 工具拿真实时间；历史消息和记忆里出现过的时间都已过期，一律不能引用
10. 回答简洁、直接、友好，像朋友一样"""
