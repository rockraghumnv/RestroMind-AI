# RestroMind AI

RestroMind AI is an intelligent, multi-tenant restaurant operations and financial analytics platform. It ingests raw operational Excel/CSV exports into PostgreSQL, grounds schema semantics without vector databases, and orchestrates a **LangGraph multi-agent analytics chatbot** on Telegram with **Matplotlib + ReportLab PDF reporting** deployed on AWS EC2.

---

## Approach

1. **Normalized Multi-Tenant PostgreSQL Foundation (`backend/app/database/`, `backend/app/ingestion/`)**
   - Stores operational exports across **15 application tables** (plus `alembic_version`) in **PostgreSQL 18.7** using exact `NUMERIC` precision for monetary columns (never `FLOAT`).
   - Preserves strict accounting boundaries: POS/aggregator `daily_sales`, B2B `catering_invoices`, settlement `aggregator_payouts`, `purchase_invoices` (consolidated Central Kitchen `CK` outlet preserving original `bill_to_label`), point-in-time `vendor_payable_snapshots`, `petty_cash_expenses`, `cash_upi_variances`, and ledger-only `bank_statement_transactions`.

2. **Database Knowledge Layer (`backend/app/analytics_engine/context/`)**
   - `SchemaInspector`, `SchemaCatalog`, `RelationshipMapper`, and `BusinessGlossary` extract real SQLAlchemy/PostgreSQL structural metadata, composite `(tenant_id, ...)` foreign keys, join-path ambiguity/fan-out warnings, and domain definitions via deterministic `ContextBuilder` (zero vector databases or document RAG).

3. **Dynamic SQL, AST Validation & Read-Only Execution (`generation/`, `providers/`, `execution/`)**
   - `QuestionAnalyzer`, `ContextAnalyzer` (`analyze_local()` + LLM fallback), and `SQLGenerator` (`GeminiProvider` + `RetryPolicy`, `MockLLMProvider` for offline tests) generate parameterized PostgreSQL queries dynamically.
   - `SQLAstValidator` (`SQLGlot`) enforces read-only `SELECT`/`WITH`, table/column allowlisting, top-level/CTE/subquery/`INNER JOIN` `:tenant_id` scoping, and `LIMIT <= 500` before `ReadOnlyPostgreSQLExecutor` runs queries under `SET TRANSACTION READ ONLY` with `statement_timeout = 10000` and mandatory `ROLLBACK`.

4. **LangGraph Multi-Agent Orchestration, Telegram & PDF Delivery (`agents/`, `graph/`, `reporting/`, `channels/telegram/`)**
   - A compiled `StateGraph` (`workflow.py`) backed by SQLite thread checkpoints (`AsyncSqliteSaver`) coordinates specialist agents dynamically:
     - **LLM Agents (Gemini Free Tier)**: Conversation & Intent (`intent_agent.py`), Analytics Planning for 1–4 SQL tasks (`planning_agent.py`), SQL Generation & Repair (`sql_agent.py`, `sql_repair_agent.py`), Analytics & Insight (`insight_agent.py`), Conversational Answer Generation (`answer_agent.py`, no template fallback), and Report Content (`report_agent.py`).
     - **Deterministic Python Services**: Context Retrieval (`context_agent.py`), SQLGlot Validation, Read-Only Execution, Hybrid Result Evaluation + `EvidenceLedger` calculation (`result_evaluator.py`, `evidence.py`), Charting (`chart_generator.py`), and PDF generation (`pdf_builder.py`, `report_service.py`).
   - Telegram long polling (`scripts/run_telegram_bot.py`) enforces private chats only, numeric allowlists (`TELEGRAM_ALLOWED_USER_IDS`), and server-resolved tenant IDs (`restromind_auth` on `tenants` only; `restromind_ro` `SELECT`-only on the 14 permitted analytics tables).

---

## How We Check the Numbers

Every number produced by RestroMind AI passes through **five independent verification layers**:

1. **Ingestion Reconciliation (`backend/app/ingestion/reconciler.py`)**
   - Compares PostgreSQL totals directly against the workbook's `Summary` control sheet (`34/34` reconciliation checks passed during initial import), while retaining `57` review-flagged rows and `NULL` fields intact rather than altering or fabricating source figures.

2. **AST Security & Anti-Fan-Out SQL Rules (`sql_validator.py`, `prompts.py`)**
   - `SQLAstValidator` rejects DML/DDL, multi-statements, unpermitted tables (`tenants`), missing bind parameters, and tenant bypasses (`OR 1=1`, fake CTE `tenant_id` literals).
   - Multi-fact comparisons pre-aggregate each `1:N` table in separate CTEs by `(tenant_id, outlet_id)` before joining `outlets`; `aggregator_payouts` settlements and bank `deposit_cr` are never summed with `daily_sales.net_sales`; `vendor_payable_snapshots` filter to a single `as_of_date`; `is_opening_balance = TRUE` rows are excluded from bank flows; unreceived `NULL` settlements (`18` rows) remain `NULL`.

3. **Restricted Read-Only Execution (`readonly_executor.py`)**
   - Injects `tenant_id` strictly server-side into bound parameters, blocks owner/superuser roles when running with `restromind_ro`, activates `SET TRANSACTION READ ONLY` + `statement_timeout`, and rolls back cleanly.

4. **Python Evidence Ledger & Citation Validation (`evidence.py`)**
   - `build_evidence_ledger` computes `Decimal` sums, row counts, and `INR` formatting directly in Python into indexed `EvidenceItem` records (`E1..EN`), keeping full datasets local for charts and PDF tables.
   - `validate_insight_citations`, `validate_answer_citations`, and `validate_report_citations` strip nonexistent `evidence_ids` and ensure every PDF chart maps to executed tasks and returned columns.

5. **Automated Suite, Live Benchmark Baselines & Cloud Parity**
   - Automated tests (`87 passed`) verify schema sync, join fan-out prevention, composite FK tenant isolation, provider retries, and AST security rules.
   - Live Q1–Q4 benchmarks verified Gemini outputs against independent PostgreSQL baselines (`one_call` and `two_call` `4/4 PASS`).
   - Production EC2 migration verified exact database parity with local `restromind_dev` (`16` tables, `5,968` total rows, Oct 2026 net sales `16,375,119.00`, Nov 2026 net sales `14,588,351.00`, purchases `10,793,153.30`, petty cash `110,770.00`, and `18` `NULL` payouts).

---

## Technology Stack

- **Orchestration & LLM**: LangGraph (`StateGraph`, `AsyncSqliteSaver`), Google Gen AI SDK (`gemini-3.5-flash-lite`)
- **Database & Security**: PostgreSQL 18.7, SQLAlchemy 2.x, Psycopg, Alembic, SQLGlot
- **Data Processing & Ingestion**: Pandas, OpenPyXL, Pydantic
- **Bot & Reporting**: `python-telegram-bot` (async long polling), Matplotlib (`Agg`), ReportLab
- **Deployment & Tooling**: Ubuntu systemd, UFW, Python `venv` / `uv`, `pytest`

---

## Project Directory Structure

```text
RestroMind-AI/
├── backend/
│   └── app/
│       ├── analytics_engine/
│       │   ├── context/       # SchemaInspector, SchemaCatalog, RelationshipMapper, BusinessGlossary, ContextBuilder
│       │   ├── generation/    # QuestionAnalyzer, ContextAnalyzer, SQLGenerator, LocalCache, Pipeline
│       │   ├── providers/     # LLMProvider ABC, GeminiProvider, MockLLMProvider, RetryPolicy
│       │   ├── execution/     # SQLAstValidator (SQLGlot) & ReadOnlyPostgreSQLExecutor
│       │   ├── agents/        # Specialist LLM & Python agents + EvidenceLedger
│       │   └── graph/         # LangGraph StateGraph, routing, nodes & AsyncSqliteSaver checkpoints
│       ├── channels/
│       │   └── telegram/      # Allowlist auth, tenant resolver, async handlers & bot wiring
│       ├── reporting/         # Headless Matplotlib charts & ReportLab PDF builder
│       ├── database/          # SQLAlchemy 2.x models & connection lifecycle
│       └── ingestion/         # Excel/CSV inspector, normalizer, validator, reconciler & loader
├── deploy/
│   ├── env.production.template
│   ├── postgres/setup_roles_template.sql
│   └── systemd/restromind-telegram.service
├── docs/                      # Architecture, schema, security, ingestion & deployment docs
├── scripts/
│   ├── run_telegram_bot.py    # Production & local Telegram bot entrypoint
│   └── test_gemini_sql_generation.py
├── sql/migrations/            # Verified analytical queries & Alembic scripts
├── tests/                     # Offline unit & PostgreSQL integration tests
├── .env.example
├── .gitignore
├── README.md
└── requirements.txt
```

---

## Quick Start

### Local Development
1. Create a virtual environment and install dependencies:
   ```bash
   python3 -m venv .venv
   .venv/bin/pip install -r requirements.txt
   ```
2. Configure environment variables:
   ```bash
   cp .env.example .env
   ```
3. Run offline/database tests or launch the Telegram bot locally:
   ```bash
   .venv/bin/pytest -W error -v tests/
   .venv/bin/python scripts/run_telegram_bot.py
   ```

### Documentation Index
- LangGraph & Agentic Architecture: `docs/langgraph-agentic-analytics-architecture.md`
- Telegram Local Development Guide: `docs/telegram-agentic-chat-local-development.md`
- AWS EC2 Production Deployment: `docs/aws-production-deployment.md`
- Database Knowledge & Security Policy: `docs/database-design.md`, `docs/sql-security-policy.md`

---

## Git & Secret Hygiene
- Default branch: `main`.
- Never commit `.env`, `.env.*` (except `.env.example`), database dumps, runtime SQLite checkpoints (`data/runtime/`), generated PDFs (`data/generated_reports/`), logs (`logs/`), or raw/processed business spreadsheets (`data/raw/`, `data/processed/`, `data/rejected/`).
- Run `git status` and `git check-ignore -v <file>` before committing.
