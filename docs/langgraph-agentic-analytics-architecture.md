# RestroMind AI — LangGraph Multi-Agent Analytics Architecture

## 1. Overview & Architectural Principles

RestroMind AI operates as a **multi-agent conversational analytics system** orchestrated by **LangGraph (`StateGraph`)** on top of the Stage 1 PostgreSQL knowledge layer, Stage 2 dynamic SQL generation pipeline, SQLGlot AST security validator, and read-only PostgreSQL executor.

Key design guarantees:
1. **Dynamic multi-agent routing**: Requests traverse a compiled `StateGraph` (`AgentGraphState`) with conditional edges, bounded SQL repair loops, bounded result-gap re-planning loops, and dynamic report branching.
2. **No template-only answer fallback**: Every final conversational answer (`AnswerGenerationAgent`), business insight (`AnalyticsInsightAgent`), intent resolution (`ConversationIntentAgent`), analytical decomposition (`AnalyticsPlanningAgent`), SQL generation/repair (`SQLGenerationAgent` / `SQLRepairAgent`), and report narrative (`ReportContentAgent`) is dynamically composed via Gemini (`LLMProvider`), while deterministic Python handles SQL validation, database execution, mathematical aggregation/formatting, Evidence Ledger grounding verification, Matplotlib charting, and ReportLab PDF generation.
3. **Zero document RAG**: PostgreSQL schema introspection (`ContextBuilder`, `SchemaCatalog`, `RelationshipMapper`, `BusinessGlossary`) remains the exclusive knowledge source — no vector databases or embeddings are used.
4. **Evidence-ledger grounding**: Verified PostgreSQL result sets are indexed into deterministic `EvidenceItem` records (`E1..EN`) before analysis; citations produced by `AnalyticsInsightAgent`, `AnswerGenerationAgent`, and `ReportContentAgent` are checked against actual ledger IDs and returned columns.
5. **Free-tier resilience**: Reuses `RetryPolicy` (bounded jittered backoff for transient `500`/`502`/`503`/`504`/RPM `429` errors, immediate stop on daily `PER_DAY` quota exhaustion), per-agent model overrides falling back to `GEMINI_MODEL`, `SchemaVersionLocalCache`, and compact evidence summaries rather than dumping huge raw tables into LLM prompts.

---

## 2. Specialist Agents (LLM vs Python)

| Agent / Component | Module | Implementation | Primary Responsibility |
|---|---|---|---|
| Auth & Tenant Context | `graph/nodes.py`, `channels/telegram/auth.py` | Python | Validates trusted `tenant_id` (server-side PostgreSQL lookup), private chat allowlist, and resets turn transients |
| Agent 1 — Conversation & Intent | `agents/intent_agent.py` | **Gemini LLM** | Classifies intent (`new_analytics`, `follow_up`, `clarification_response`, `report_request`, `greeting`, `out_of_scope`), resolves follow-up references, detects prior-data PDF reuse |
| Agent 2 — Analytics Planning | `agents/planning_agent.py` | **Gemini LLM** | Decomposes questions into 1–4 focused `AnalyticsTaskSpec` tasks (`sub_question`, `purpose`, `depends_on`) |
| Agent 3 — Database Context | `agents/context_agent.py` | **Python + conditional Gemini fallback** | Reuses Stage 1 `ContextBuilder` + `SchemaVersionLocalCache` + `analyze_local()`, falling back to `ContextAnalyzer.analyze()` on ambiguous join paths/gaps |
| Agent 4 — SQL Generation | `agents/sql_agent.py` | **Gemini LLM** (via Stage 2 `SQLGenerator`) | Generates dynamic PostgreSQL queries per task using bounded concurrency (`ThreadPoolExecutor(max_workers=2)`) |
| Agent 5 — SQL Validation | `agents/sql_agent.py` | **Python** (`SQLAstValidator`) | Enforces PostgreSQL SQLGlot AST allowlist (`SELECT`/`WITH`, `:tenant_id` across CTEs/subqueries/`INNER JOIN`s, `LIMIT <= 500`, parameter parity) |
| SQL Repair Agent | `agents/sql_repair_agent.py` | **Gemini LLM** | Repairs AST validation or recoverable PostgreSQL execution errors (`repair_attempts < 2`) and always loops back to `sql_validation` |
| Agent 6 — Read-Only Execution | `agents/sql_agent.py` | **Python** (`ReadOnlyPostgreSQLExecutor`) | Executes only validated SQL with server-bound `tenant_id`, `SET TRANSACTION READ ONLY`, `statement_timeout = 10000`, `ROLLBACK` |
| Agent 7 — Result Evaluation | `agents/result_evaluator.py`, `agents/evidence.py` | **Hybrid (Python + conditional Gemini)** | Checks completeness/row caps/NULLs, constructs Python `EvidenceLedger`, optionally triggers Gemini gap review on complex multi-query/partial plans |
| Agent 8 — Analytics & Insights | `agents/insight_agent.py` | **Gemini LLM** | Analyzes `EvidenceLedger` rankings, trends, anomalies, and caveats while linking findings to `evidence_ids` |
| Report Decision | `agents/report_agent.py` | **Python** | Evaluates explicit PDF requests and multi-metric/multi-period/high-row complexity signals |
| Agent 9 — Answer Generation | `agents/answer_agent.py` | **Gemini LLM** | Dynamically composes conversational Telegram responses (no Python template fallback), validates `referenced_evidence_ids` |
| Report Content Agent | `agents/report_agent.py` | **Gemini LLM** | Creates structured report sections, chart recommendations (column-verified), methodology, and caveats |
| PDF & Chart Builder | `reporting/report_service.py` | **Python** (`Matplotlib` + `ReportLab`) | Plots verified datasets headless and renders multi-page A4 PDF reports under `data/generated_reports/` |

---

## 3. LangGraph StateGraph Topology

```mermaid
flowchart TD
    START([START]) --> AUTH[authenticate_context]
    AUTH --> INTENT[conversation_intent]
    INTENT -->|clarification| CLAR[clarification_response] --> END([END])
    INTENT -->|out_of_scope / greeting| SCOPE[scope_response] --> END
    INTENT -->|error / quota| ERR[error_response] --> END
    INTENT -->|reuse_report| RDEC[report_decision]
    INTENT -->|analytics| PLAN[analytics_planning]

    PLAN -->|clarification| CLAR
    PLAN -->|error / quota| ERR
    PLAN -->|context| CTX[database_context]

    CTX -->|all clarify| CLAR
    CTX -->|sql_generation| SQLGEN[sql_generation]

    SQLGEN -->|all clarify| CLAR
    SQLGEN -->|sql_validation| SQLVAL[sql_validation]

    SQLVAL -->|validation_failed & attempts < 2| REPAIR[sql_repair]
    SQLVAL -->|validated| EXEC[readonly_execution]
    SQLVAL -->|exhausted| ERR

    REPAIR --> SQLVAL
    EXEC -->|recoverable SQL error & attempts < 2| REPAIR
    EXEC --> EVAL[result_evaluation]

    EVAL -->|gap & replan < 1| PLAN
    EVAL -->|0 executed / error| ERR
    EVAL -->|sufficient| INSIGHT[analytics_insight]

    INSIGHT --> RDEC --> ANS[answer_generation]
    ANS -->|error / quota| ERR
    ANS -->|should_generate_pdf = false| FIN[finalize_turn] --> END
    ANS -->|should_generate_pdf = true| RCONT[report_content] --> PDF[pdf_builder] --> FIN
```

---

## 4. State Schema & Multi-Turn Checkpointing

- `AgentGraphState` (`backend/app/analytics_engine/graph/state.py`) maintains:
  - **Trusted identity**: `trusted_tenant_id`, `tenant_label`, `telegram_user_id`, `telegram_chat_id`, `request_id`.
  - **Checkpoint conversation memory**: `conversation_history` (bounded last 12 messages), `last_resolved_question`, `prior_sql_tasks` (enabling follow-up `"Generate a PDF report for this"` without redundant SQL execution).
  - **Per-turn workspace**: `intent`, `analytical_plan`, `sql_tasks`, `evidence_ledger`, `insights`, `report_decision`, `answer_draft`, `report_content`, `report_artifact`, loop counters (`repair_attempts`, `replan_attempts`), and per-agent token/latency telemetry (`execution_metrics`).
- `ThreadCheckpointManager` (`backend/app/analytics_engine/graph/checkpoint.py`) wraps LangGraph's `AsyncSqliteSaver` (`data/runtime/langgraph_checkpoints.sqlite`) plus `user_thread_sessions` epoch tracking:
  - Thread IDs take the form `tg:<tenant_id>:u:<user_id>:c:<chat_id>:s<epoch>`, guaranteeing strict per-tenant/user/chat isolation.
  - `/new` deletes the old checkpoint thread via `adelete_thread(...)` and bumps `session_epoch`.
  - Checkpointing stays decoupled via `BaseCheckpointSaver`, allowing drop-in swap to PostgreSQL/Redis savers during future hosting without altering graph nodes.

---

## 5. Multi-Query Execution, Repair & Error Recovery

- **Bounded multi-query plans**: `AnalyticsPlanningAgent` produces up to 4 focused tasks per question so cross-period or cross-domain requests execute cleanly without stuffing conflicting grains into one brittle SQL statement.
- **Idempotent task progression**: Each `SQLTaskArtifact` transitions independently (`pending` -> `context_ready` -> `sql_generated` -> `validated` -> `executed`), so a repair cycle on task `t2` only re-validates and executes `t2` without re-running completed `t1`.
- **Quota & security boundaries**:
  - No LLM agent can supply or override `tenant_id`, timeouts (`10s`), or row limits (`500`).
  - `ProviderQuotaExhaustedError` routes immediately to `error_response` (`quota_exhausted`) without retry waste and leaves prior turn checkpoints intact.
  - Loop safety is enforced both per-state (`repair_attempts <= 2`, `replan_attempts <= 1`) and globally (`LANGGRAPH_RECURSION_LIMIT=50`).

---

## 6. PDF Reporting & Telegram Delivery

- `PDFReportService` (`backend/app/reporting/report_service.py`) is fully decoupled from Telegram and LangGraph so future REST APIs, dashboards, or scheduled jobs can reuse `build_report(...)` directly.
- Reports automatically build when explicitly requested **or** when complexity warrants (e.g., `>= 2` SQL tasks, multi-period comparisons, wide multi-column outlet matrices, or rows exceeding `TELEGRAM_MAX_DISPLAY_ROWS`), while simple lookups stay concise inline messages.
- Charts are plotted via headless `Matplotlib` (`Agg`) strictly from verified rows; PDFs are assembled with `ReportLab` under `REPORT_OUTPUT_DIR` (`data/generated_reports/`), attached via Telegram `send_document`, and temporary files are removed immediately after delivery.

---

## 7. Future Web / API Hosting Readiness

To expose this system later over FastAPI or scheduled automations:
1. Swap `AsyncSqliteSaver` with a shared `PostgresSaver` implementing `BaseCheckpointSaver`.
2. Instantiate `AgenticAnalyticsOrchestrator` once in FastAPI lifespan and invoke `orchestrator.handle_message(AnalyticsChatRequest(...))` from authenticated API routes (binding `trusted_tenant_id` from JWT/session middleware).
3. Stream or persist `ReportBuildResult` artifacts to object storage instead of deleting immediately after Telegram `send_document`.
