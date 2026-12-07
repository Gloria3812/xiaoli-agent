# Xiao Li · 小璃

English | [中文](README.md)

![cover](docs/cover.jpg)

A self-hosted personal AI companion with a glass-morphism web UI, streaming chat, long-term memory, tools, and multi-user data isolation.

> Personal project — built to explore agent architecture, streaming UX and product design. No data or API keys are included in this repository.

## Features

- **Streaming chat** — FastAPI + SSE, token-by-token output with a visible ReAct trace (thinking / tool call / tool result).
- **Agent brain** — tool-calling loop with web search, web fetch, weather, file I/O, knowledge base and todo tools.
- **Long-term memory** — after each conversation the agent decides what is worth remembering, updates a per-user memory store, and injects a memory summary into the next turn.
- **RAG knowledge base** — per-user text knowledge directory, chunked and embedded (falls back to keyword search when embeddings are unavailable).
- **Product surfaces** — daily todo panel, news feed, calendar-based conversation history, music player, and a Personal dashboard.
- **User understanding** — a 9-dimension profile (identity, communication, emotions, taste, relationships, work, rhythm, vulnerabilities, relationship with the assistant) derived from memories and recent chats, with per-dimension evidence and gaps.
- **Emotion forecast** — per-day sentiment scores for the last 7 days plus a short, specific observation.
- **Interest universe** — free-form tags mapped into 10 interest categories, weighted by recency (90-day half-life) and filtered by a confidence threshold.
- **Themes** — two built-in visual themes (Frozen Rose, Gleaming Scales) plus user-created themes (intro image + main image).
- **Multi-user (phase 1)** — register/login, PBKDF2 password hashing, HttpOnly session cookies, and fully separated per-user data directories (sessions, memory, todos, settings, profile/persona, uploads, knowledge, caches). Each user can configure their own API key and SMTP mailbox.

## Architecture

```text
Browser (single-page vanilla JS, glass UI)
        │  SSE / REST
        ▼
FastAPI backend (backend/main.py)
        │
        ├── auth + per-user context (backend/multiuser.py)
        │      ├── data/users/<uid>/sessions.json
        │      ├── data/users/<uid>/memory.json
        │      ├── data/users/<uid>/todos.json
        │      ├── data/users/<uid>/settings.json   (API key / SMTP)
        │      ├── data/users/<uid>/uploads/
        │      └── data/users/<uid>/knowledge/
        │
        └── agent package (backend/agent/)
               ├── core.py      ReAct loop + streaming
               ├── llm.py       OpenAI-compatible client
               ├── memory.py    long-term memory
               ├── rag.py       knowledge base / embeddings
               ├── tools.py     tool implementations
               ├── sessions.py  conversation store
               └── scheduler.py / pusher.py / watch.py (phase 2)
```

## Quick start

Requirements: Python 3.10+.

```bash
git clone https://github.com/Gloria3812/xiaoli-agent.git
cd xiaoli-agent
python -m venv .venv
# Windows: .venv\Scripts\activate
source .venv/bin/activate
pip install -r requirements.txt

cp backend/.env.example backend/.env   # optional: server-level fallback keys

cd backend
python -m uvicorn main:app --host 127.0.0.1 --port 8000
```

Open <http://127.0.0.1:8000>.

1. Click **登录 / 注册** on the intro screen and register the first account.
2. Open **Settings → 功能配置** and fill in your API base URL, model name and API key (any OpenAI-compatible service works).
3. Start chatting.

> No demo account or preloaded personal data ships with the repo. The first account starts with an empty workspace.

## Configuration

- **Server-level fallback** — copy `backend/.env.example` to `backend/.env` and fill `DEEPSEEK_API_KEY` / `ZHIPU_API_KEY` / `TAVILY_API_KEY` if you want a shared default.
- **Per-user configuration** — API key, base URL and model are stored per user and can be changed from Settings → 功能配置; SMTP settings live in the same page.
- **Theme images** — placeholders are included in `img/`. Replace them with your own images (same filenames) or add themes from the intro screen.
- **Music** — the player reads `music/` at the project root. Add your own audio files; the directory is intentionally not tracked.

## Data & privacy

- Everything is stored locally under `backend/data/users/<uid>/`.
- `backend/data/`, `backend/knowledge/`, `.env`, `music/`, `custom-themes/` and logs are git-ignored.
- Passwords are hashed with PBKDF2-HMAC-SHA256 (200k iterations). Session cookies are HttpOnly and SameSite=Lax.
- **Do not expose this app to the public internet without HTTPS and a reverse proxy.** The current session cookie is not `Secure`; there is no password reset, email verification or rate limiting.

## Known limitations (phase 1)

- Authenticated requests and chats are **serialized** globally because the underlying agent package relies on module-level singletons. Concurrent users queue rather than corrupt each other's data.
- Background push jobs (daily news / evening encouragement) and keyword monitoring are disabled; they were global and would leak across users. Per-user scheduling is phase 2.
- Music and custom themes are shared across users; UI preference chips/toggles remain per-browser `localStorage`.
- The frontend is a single large `index.html`; splitting CSS/JS into modules is a planned refactor.

## Assets & licenses

- Code: MIT (see `LICENSE`).
- Font Awesome icons: [Font Awesome Free](https://fontawesome.com/), CC BY 4.0.
- Fonts under `fonts/` are bundled with the project owner's commercial licenses.
- Theme/placeholder imagery is licensed to the project owner. Replace it if you redistribute this repository.
- Do not commit third-party music, wallpapers or fonts you are not licensed to redistribute.

## Acknowledgements

Built with FastAPI, OpenAI-compatible APIs, and a lot of iteration on streaming UX, glass materials and agent memory design.
