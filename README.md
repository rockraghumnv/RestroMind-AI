# RestroMind AI

RestroMind AI is a modular restaurant operations and financial intelligence platform designed to transform raw restaurant spreadsheets and transactional exports into clean, validated, queryable data stored in PostgreSQL.

---

## Current Development Scope (Phase 1)

This repository is currently in **Phase 1: Excel/CSV Data Preprocessing, Validation, and PostgreSQL Ingestion**.

Phase 1 focuses exclusively on building a reliable, auditable data foundation:

- **Preprocessing**: Reading and normalizing raw restaurant Excel (`.xlsx`, `.xls`) and CSV files.
- **Validation**: Enforcing schema, data-type, and business-rule checks, separating clean records from rejected records.
- **PostgreSQL Ingestion**: Persisting validated records cleanly into PostgreSQL using SQLAlchemy and Alembic migrations.

> **Out of Scope for Phase 1:** Future AI and analytics capabilities—including RAG pipelines, LangGraph agents, LLM integrations, embeddings or vector databases, conversational AI, and automated report generation—are **outside the current development phase** and will be introduced in later phases on top of this modular foundation.

---

## Technology Stack

- **API Framework**: FastAPI, Uvicorn
- **Data Processing**: Pandas, OpenPyXL
- **Database & Migrations**: PostgreSQL, SQLAlchemy, Psycopg, Alembic
- **Configuration**: python-dotenv
- **Testing**: pytest

---

## Project Directory Structure

```text
RestroMind-AI/
├── backend/
│   └── app/
│       ├── database/         # Database engine, models, and session management
│       ├── preprocessing/    # Excel/CSV parsing and normalization
│       ├── validation/       # Schema and business-rule validation
│       ├── ingestion/        # PostgreSQL ingestion pipelines
│       └── main.py           # Application entry point
├── data/
│   ├── raw/                  # Incoming raw restaurant Excel/CSV files (gitignored)
│   ├── processed/            # Cleaned/validated datasets (gitignored)
│   └── rejected/             # Rejected records containing business data (gitignored)
├── sql/
│   └── migrations/           # SQL migration scripts
├── tests/                    # Automated unit and integration tests
├── docs/                     # Project documentation
├── .env.example              # Environment variable template (no real secrets)
├── .gitignore                # Git exclusion rules for secrets, caches, and data
├── README.md                 # Project overview and setup instructions
└── requirements.txt          # Phase 1 Python dependencies
```

---

## Local Development Setup

> Initial foundation instructions only; application modules and database schemas will be added in subsequent Phase 1 tasks.

1. **Create and activate a Python virtual environment:**

   ```bash
   python3 -m venv .venv
   source .venv/bin/activate
   ```

2. **Install Phase 1 dependencies:**

   ```bash
   pip install -r requirements.txt
   ```

3. **Configure environment variables:**

   Copy `.env.example` to `.env` and replace placeholder values with your local settings:

   ```bash
   cp .env.example .env
   ```

   Ensure `.env` is never committed to version control.

---

## Git Workflow

- **Default Branch**: `main`
- **Data & Secret Hygiene**:
  - Never commit `.env`, `.env.*` (except `.env.example`), database credentials, or database dumps/backups.
  - Never commit raw, processed, or rejected restaurant Excel/CSV files (`data/raw/`, `data/processed/`, `data/rejected/` keep only `.gitkeep`).
- **Pre-commit Check**:
  - Run `git status` before staging or committing to ensure no sensitive files or business datasets are untracked/staged by mistake.
  - Use `git check-ignore -v <file>` to confirm sensitive or data files are properly ignored.
