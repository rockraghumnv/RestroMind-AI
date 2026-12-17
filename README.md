# RestroMind AI

RestroMind AI is an intelligent restaurant analytics assistant built for restaurant owners and operations teams. You can ask everyday business questions in plain English through **Telegram**, get clear verified answers and charts, and download easy-to-read **PDF reports** whenever a table or comparison needs deeper detail.

### Live Links
- **Live Demo Video**: [Watch Demo on YouTube](https://youtu.be/Ua9zS4RUt9s)
- **Live Telegram Bot**: [Chat with @RestroMind_AI_bot](https://t.me/RestroMind_AI_bot) (`@RestroMind_AI_bot`)

---

## Why a Relational Database (and Not a Vector Database)?

We use a relational database (PostgreSQL) instead of a vector database because restaurant operations and financial records are strictly structured and interconnected across outlets, sales, vendors, invoices, payouts, and bank transactions, requiring exact math and verified table relationships rather than approximate similarity search.

---

## How It Works (Simple Overview)

1. **Structured Restaurant Database**
   - All business records (outlets, daily sales, catering invoices, Swiggy/Zomato payouts, vendor purchases, pending vendor payables, petty cash, and bank statements) are stored in **PostgreSQL** across **15 application tables**.
   - Every monetary amount uses exact decimal precision (never approximate floating-point math), and each restaurant chain's data is kept strictly separated.

2. **Smart AI Analytics Workflow**
   - Powered by **LangGraph** and **Google Gemini** (`gemini-3.5-flash-lite`), the assistant understands your question, checks which restaurant tables are needed, writes safe database queries on the fly, verifies every result, and explains the numbers in plain business English.
   - Multi-step questions (like comparing months or checking why sales changed) are automatically planned into smaller checks before forming the final answer.
   - When a question returns a large table or multi-outlet breakdown, the system automatically creates charts and attaches a clean **PDF summary report**.

3. **Safe, Read-Only Data Access**
   - Every generated query is checked before running to make sure it can only **read** data (no edits, deletes, or structural changes are allowed), runs under a restricted read-only database user, and is strictly locked to your restaurant's ID.

4. **How We Check the Numbers**
   - **Data import checks**: Imported spreadsheets are balanced against the workbook's `Summary` control sheet (`34/34` checks passed), while missing or unconfirmed items stay honestly marked as pending rather than guessed or filled with zeros.
   - **No double-counting**: Bank deposits and Swiggy/Zomato payouts are kept separate from POS sales revenue so money transfers are never counted twice as extra sales.
   - **Exact Python calculations**: Totals, differences, and percentages are calculated in Python directly from the database rows before writing the final answer or PDF.
   - **Automated tests**: `87` automated tests check database relationships, tenant separation, security rules, and AI workflow behavior.

---

## Data Ingestion (Additional Feature)

In addition to the Telegram analytics chatbot, this project includes a standalone **Excel/CSV Data Ingestion Pipeline** (`backend/app/ingestion/`). It reads raw or cleaned multi-sheet restaurant spreadsheets, standardizes outlet and vendor names, validates mixed date formats, reconciles totals against summary sheets, and safely loads records into PostgreSQL without creating duplicates.

### How to Run Data Ingestion

1. Make sure your virtual environment is active and `.env` points to your PostgreSQL database (`DATABASE_URL`).
2. Run a **Dry Run** first to inspect the spreadsheet, check date parsing, and verify financial reconciliation **without writing to PostgreSQL**:
   ```bash
   .venv/bin/python -m backend.app.ingestion.cli \
     --file data/processed/restaurant_cleaned_v2.xlsx \
     --tenant-code NAMMA_OOTA \
     --tenant-name "Namma Oota Kitchens Pvt Ltd" \
     --mode dry_run
   ```
3. Once the dry-run report looks good, run the **Actual Import** (requires `--approve`):
   ```bash
   .venv/bin/python -m backend.app.ingestion.cli \
     --file data/processed/restaurant_cleaned_v2.xlsx \
     --tenant-code NAMMA_OOTA \
     --tenant-name "Namma Oota Kitchens Pvt Ltd" \
     --mode import \
     --approve
   ```
   - Optional flags:
     - `--date-order DMY` (default) or `STRICT` for date parsing.
     - `--on-duplicate error` (default) or `skip` to safely ignore an already-imported file.
   - Detailed ingestion reports are saved automatically under `logs/ingestion_reports/`.

---

## Project Structure

```text
RestroMind-AI/
├── backend/app/
│   ├── database/          # Database connection and table definitions
│   ├── ingestion/         # Additional feature: Excel/CSV reader, validator, reconciler & loader
│   ├── analytics_engine/  # AI agents, schema guide, SQL generator, validator & LangGraph workflow
│   ├── channels/telegram/ # Telegram bot login checks and chat handlers
│   └── reporting/         # Charts and PDF report builder
├── deploy/                # Production server templates (systemd & PostgreSQL roles)
├── docs/                  # Detailed architecture, database, ingestion & deployment guides
├── scripts/
│   └── run_telegram_bot.py
├── sql/migrations/        # Database migrations and verified analytical SQL
├── tests/                 # Automated test suite
├── .env.example
├── README.md
└── requirements.txt
```

---

## Quick Start

1. **Create a Python virtual environment and install packages:**
   ```bash
   python3 -m venv .venv
   .venv/bin/pip install -r requirements.txt
   ```
2. **Set up your environment file:**
   ```bash
   cp .env.example .env
   ```
   Fill in your PostgreSQL connection details, Gemini API key, and Telegram bot token inside `.env`.
3. **Run the automated test suite:**
   ```bash
   .venv/bin/pytest -W error -v tests/
   ```
4. **Start the Telegram bot locally:**
   ```bash
   .venv/bin/python scripts/run_telegram_bot.py
   ```

---

## Useful Documentation

- **Ingestion Guide & Mapping**: `docs/ingestion-architecture.md`, `docs/ingestion-mapping.md`
- **Telegram Local Setup**: `docs/telegram-agentic-chat-local-development.md`
- **AWS EC2 Production Deployment**: `docs/aws-production-deployment.md`
- **Database Design & Security**: `docs/database-design.md`, `docs/sql-security-policy.md`
