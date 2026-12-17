# RestroMind AI — Telegram Agentic Analytics Local Development Guide

This guide explains how to configure and run the RestroMind AI multi-agent LangGraph analytics bot locally on Telegram using your existing PostgreSQL `restromind_dev` database and Gemini API Free Tier credentials.

---

## 1. Prerequisites

- Local PostgreSQL running on port `5434` (`restromind_dev`) with migrated tables and ingested tenant data (e.g. `NAMMA_OOTA`, UUID `983133e4-6885-4380-b491-a8855c092b3c`).
- Python virtual environment `.venv` with project dependencies installed (`langgraph`, `langgraph-checkpoint-sqlite`, `aiosqlite`, `python-telegram-bot`, `reportlab`, `matplotlib`, `google-genai`, `sqlglot`, `sqlalchemy`, `psycopg`, `pydantic`).
- Valid Google AI Studio API key (`GEMINI_API_KEY`).

---

## 2. Create a Telegram Bot via `@BotFather`

1. Open Telegram and start a chat with **@BotFather**.
2. Send `/newbot` and follow the prompts to set a display name (e.g., `RestroMind Analytics`) and username ending in `bot` (e.g., `restromind_analytics_bot`).
3. Copy the HTTP API token provided by BotFather (`123456789:ABC...`). **Never commit this token to Git.**
4. *(Optional)* Configure commands cleanly via BotFather `/setcommands`:
   ```text
   start - Initialize workspace greeting
   help - Show supported analytics & commands
   status - Check active tenant, model & thread state
   new - Start a fresh conversation thread
   id - Show your numeric Telegram user ID
   ```

---

## 3. Configure `.env`

Copy any missing settings from `.env.example` into your local Git-ignored `.env` file without overwriting existing database or Gemini credentials:

```env
APP_ENV=development
DATABASE_URL=postgresql+psycopg://restromind_app:YOUR_APP_PASSWORD@localhost:5434/restromind_dev
# Optional dedicated read-only role; in APP_ENV=development, if omitted, executor enforces
# SQLGlot AST validation + SET TRANSACTION READ ONLY + 10s statement_timeout + ROLLBACK.
# READONLY_DATABASE_URL=postgresql+psycopg://restromind_ro:YOUR_RO_PASSWORD@localhost:5434/restromind_dev
ALLOW_DEV_TX_READONLY=true

GEMINI_API_KEY=your_gemini_api_key_here
GEMINI_MODEL=gemini-3.5-flash-lite

# Optional specialist model overrides (leave blank to share GEMINI_MODEL)
GEMINI_INTENT_MODEL=
GEMINI_PLANNER_MODEL=
GEMINI_SQL_MODEL=
GEMINI_ANALYST_MODEL=
GEMINI_ANSWER_MODEL=
GEMINI_REPORT_MODEL=

# Telegram bot authentication & tenant binding
TELEGRAM_BOT_TOKEN=123456789:your_botfather_token
TELEGRAM_ALLOWED_USER_IDS=your_numeric_telegram_user_id
TELEGRAM_DEFAULT_TENANT_ID=NAMMA_OOTA

TELEGRAM_MAX_CONCURRENT_REQUESTS=2
TELEGRAM_MAX_DISPLAY_ROWS=30

LANGGRAPH_CHECKPOINT_PATH=data/runtime/langgraph_checkpoints.sqlite
LANGGRAPH_RECURSION_LIMIT=50

REPORT_OUTPUT_DIR=data/generated_reports
REPORT_AUTO_GENERATION=true
```

### Finding and Allowlisting Your Telegram User ID

Security is fail-closed: if `TELEGRAM_ALLOWED_USER_IDS` is blank or your numeric user ID is missing, the bot rejects analytics requests before calling Gemini or PostgreSQL.

1. Set `TELEGRAM_BOT_TOKEN` and `TELEGRAM_DEFAULT_TENANT_ID` in `.env` (temporarily leave `TELEGRAM_ALLOWED_USER_IDS=` empty).
2. Start the bot locally (`.venv/bin/python scripts/run_telegram_bot.py`).
3. Open a **private** direct chat with your bot and send `/id`. The bot prints your numeric Telegram user ID without calling Gemini or PostgreSQL.
4. Add that numeric ID to `.env`:
   ```env
   TELEGRAM_ALLOWED_USER_IDS=your_numeric_user_id
   ```
5. Stop the bot (`Ctrl+C`) and restart it.

*(Note: Group/channel chats are disabled by design; private direct chats only.)*

---

## 4. Starting the Local Bot

Run from the repository root:

```bash
.venv/bin/python scripts/run_telegram_bot.py
```

At startup, the script:
- Verifies `.env` settings (`TELEGRAM_BOT_TOKEN`, `GEMINI_API_KEY`, `TELEGRAM_DEFAULT_TENANT_ID`) without logging credentials.
- Verifies the configured active tenant against PostgreSQL `tenants`.
- Initializes SQLite WAL checkpoint storage at `LANGGRAPH_CHECKPOINT_PATH` (`data/runtime/langgraph_checkpoints.sqlite`).
- Begins long polling via `python-telegram-bot`.

Press `Ctrl+C` to gracefully close SQLite checkpoints and PostgreSQL connection pools.

---

## 5. Conversation & Testing Flows

### Simple Queries (Concise Direct Reply)
- `"What were total net sales by outlet in October 2026?"`
- `"Show unpaid catering invoices."`
- `"Which Swiggy and Zomato payouts in October 2026 are pending or have short receipts?"`

### Complex Comparative & Root-Cause Queries (Multi-Query Plan + Auto PDF)
- `"Compare October and November sales across our outlets, identify which outlets declined, and check if purchases explain the change."`
- `"Compare outlet-wise net sales, purchase invoice totals, and petty cash expenses for October 2026."`

### Multi-Turn Follow-Ups (Checkpoint Memory)
- Follow-up 1: `"Break that down by Swiggy and Zomato"`
- Follow-up 2: `"Show only Whitefield and Koramangala"`
- Follow-up 3: `"Generate a PDF report for this"` (reuses verified checkpoint results to build charts + formatted PDF!)

### Resetting Conversation Context
- Send `/new` to delete the active checkpoint thread and advance the session epoch cleanly.

---

## 6. Troubleshooting

| Issue | Likely Cause | Fix |
|---|---|---|
| `TELEGRAM_BOT_TOKEN is not set` | Missing token in `.env` | Add valid BotFather token to `.env` |
| `Access denied: TELEGRAM_ALLOWED_USER_IDS is empty` or `not allowlisted` | Numeric user ID not allowlisted | Run `/id` in private chat and add ID to `TELEGRAM_ALLOWED_USER_IDS` |
| `Configured tenant ... does not exist` | Invalid UUID / `tenant_code` | Set `TELEGRAM_DEFAULT_TENANT_ID=NAMMA_OOTA` (or tenant UUID) |
| `Gemini Free Tier quota or rate limit is temporarily exhausted` | RPD/RPM limit hit on AI Studio Free Tier | Wait for rate-limit window reset; prior turn state remains saved cleanly |
| `ReadOnlyConfigurationError` | `APP_ENV` not `development` and `READONLY_DATABASE_URL` unset | Provision `READONLY_DATABASE_URL` or set `APP_ENV=development` + `ALLOW_DEV_TX_READONLY=true` |
| Missing `backend` module when running script | Running outside virtual environment or old checkout | Always launch `.venv/bin/python scripts/run_telegram_bot.py` from repo root |
