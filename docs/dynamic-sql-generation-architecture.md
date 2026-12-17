# RestroMind AI — Dynamic SQL Generation Architecture (Stage 2)

> [!NOTE]
> Stage 2 + controlled Stage 3-preview implement **provider-independent dynamic SQL generation (`MockLLMProvider` + `GeminiProvider`)**, local `schema_version` caching, free-tier token optimization (`auto`/`one_call` with `two_call` fallback), SQLGlot PostgreSQL AST validation, and controlled read-only PostgreSQL execution. Full FastAPI/UI integration, automated SQL repair loops, LangGraph orchestration, and result caching remain deferred to later stages.

---

## 1. Purpose & Design Principles

Stage 2 connects Stage 1's deterministic Database Knowledge Foundation (`backend/app/analytics_engine/context/`) to a provider-independent LLM pipeline under `backend/app/analytics_engine/`:

```text
backend/app/analytics_engine/
├── context/                       # Stage 1: SchemaInspector, SchemaCatalog, RelationshipMapper, Glossary, ContextBuilder
├── providers/
│   ├── __init__.py
│   ├── base.py                    # LLMProvider ABC, ModelConfig, LLMMessage, LLMResponse, TokenUsage, ProviderError hierarchy
│   ├── retry.py                   # Bounded transient RetryPolicy (HTTP 500/502/503/504, transient 429; fail-fast on daily quota)
│   ├── gemini_provider.py         # Google Gen AI SDK adapter with secret redaction & structured Pydantic output
│   └── mock_provider.py           # Deterministic schema-prompt-driven MockLLMProvider for offline tests
├── generation/
│   ├── __init__.py
│   ├── models.py                  # Pydantic v2 models (QuestionAnalysis, AnalyzedContext, SQLGenerationDraft, SQLGenerationResult)
│   ├── exceptions.py              # Stage 2 typed exception hierarchy
│   ├── local_cache.py             # SchemaVersionLocalCache (schema_version-keyed deterministic context bundle cache)
│   ├── question_analyzer.py       # Deterministic intent, metrics, dimensions, dates, filters, and hint extraction
│   ├── prompts.py                 # Compact JSON prompts for Call 1 (Context) & Call 2 (SQL)
│   ├── context_analyzer.py        # Stage 1 ContextBuilder + local deterministic prepare & optional Call 1 LLM selection
│   ├── sql_generator.py           # Ambiguity gate + Call 2 LLM generation + Stage 2 conformance verifier
│   └── pipeline.py                # End-to-end DynamicSQLPipeline coordinator (`analysis_mode`: "auto" | "one_call" | "two_call")
└── execution/                     # Stage 3-preview controlled verification
    ├── __init__.py
    ├── exceptions.py              # SQLValidationError & ReadOnlyExecutionError
    ├── models.py                  # ExecutionConfig, SQLValidationReport, ReadOnlyExecutionResult
    ├── sql_validator.py           # Strict PostgreSQL SQLGlot AST validator (tenant isolation, CTE passthrough, LIMIT <= 500)
    └── readonly_executor.py       # Parameterized executor enforcing READ ONLY tx, statement_timeout, row limits, & rollback
```

Key design principles:
1. **Dynamic, not template-locked**: SQL queries are composed dynamically from `QuestionAnalysis` and `AnalyzedContext` rather than looked up from a fixed dictionary of canned SQL strings.
2. **Strict Stage 1 grounding**: Every table, column, and FK join condition is verified against `SchemaCatalog` and `RelationshipMapper`; restricted tables (`tenants`, `query_permitted=False`) never enter prompts or generated SQL.
3. **Separated responsibilities**: Context selection (`ContextAnalyzer`) and SQL drafting (`SQLGenerator`) use separate prompts, schemas, and calls so each step remains independently testable and inspectable.

---

## 2. End-to-End Stage 2 Flow

```mermaid
flowchart TD
    Q["User Question"] --> QA["QuestionAnalyzer<br/>(intent, metrics, dimensions, dates, filters)"]
    QA --> CB["Stage 1 ContextBuilder.build_context(question)"]
    CB --> CA1["ContextAnalyzer<br/>(essential column backfill + Call 1 ContextSelectionDecision)"]
    CA1 --> VER1["SchemaCatalog Verification & Path Scoping"]
    VER1 --> GATE{"Blocking Ambiguity<br/>or No Tables?"}
    GATE -- Yes --> CLAR["SQLGenerationResult<br/>(status='clarification_required', sql_query=None)"]
    GATE -- No --> SG["SQLGenerator<br/>(Call 2 SQLGenerationDraft with compact AnalyzedContext)"]
    SG --> VER2["Stage 2 Conformance Check<br/>(tables/columns/CTEs, :params, :tenant_id)"]
    VER2 --> RES["SQLGenerationResult<br/>(status='success', parameterized sql_query)"]
```

1. **`QuestionAnalyzer`**: Parses metrics, grouping dimensions, sorting/limits, filter flags, and half-open ISO date ranges (`>= start_date AND < end_date_exclusive`) deterministically without inventing domain definitions.
2. **`ContextBuilder` -> `ContextAnalyzer`**: Calls `ContextBuilder.build_context(question)` (`Stage 1`), preserves essential structural/date/key columns on Stage 1's candidate tables if column truncation clipped a required filter column (e.g., `purchase_invoices.invoice_date`), invokes **Call 1** (`ContextSelectionDecision`), validates every chosen table/column against `SchemaCatalog`, and scopes join paths cleanly.
3. **Ambiguity Check**: If genuine unresolved ambiguity exists (e.g., `AMBIGUOUS_CATERING_SOURCE` on mixed POS revenue vs. B2B invoice receivable questions, unresolved vendor snapshot vs. bill grain, or multi-path counter cash joins), execution halts before Call 2 and returns `status="clarification_required"` with `sql_query=None`.
4. **`SQLGenerator`**: Receives **only** the compact, verified `AnalyzedContext` (never the entire schema catalog), invokes **Call 2** (`SQLGenerationDraft`), verifies that all referenced tables/columns/aliases belong to `AnalyzedContext`, confirms read-only `SELECT`/`WITH` structure, verifies bind parameter completeness, and requires `:tenant_id` without allowing the model to populate `parameters["tenant_id"]`.

---

## 3. Provider Abstraction & Trade-Offs

`LLMProvider` (`providers/base.py`) decouples Stage 2 from specific SDKs (OpenAI, Gemini, Anthropic, local models):
- Accepts `Sequence[LLMMessage]` + `ModelConfig` (`model_name`, `temperature`, `max_tokens`, `timeout_seconds`, `extra_options`).
- Enforces `generate_structured(messages, response_model)` validation into Pydantic models, converting malformed/empty JSON into `ProviderResponseError`.
- Translates transport/API failures (`ProviderTimeoutError`, `ProviderRateLimitError`, `ProviderConfigurationError`) into `ProviderExecutionError` without leaking secrets.

### Trade-Offs: Same vs. Separate Providers/Models for Call 1 and Call 2
`DynamicSQLPipeline` accepts `context_provider` and an optional `sql_provider`:
- **Using one provider/model initially**: Simpler configuration, consistent billing/rate-limit handling, and zero multi-vendor SDK maintenance during early Stage 2 stabilization.
- **Splitting into two calls (rather than one prompt)**: Cuts prompt bloat before SQL synthesis, exposes an auditable ambiguity gate before SQL generation runs, and makes it trivial in later stages to pair a lightweight fast model for Call 1 (`context_provider`) with a stronger reasoning model for Call 2 (`sql_provider`).

---

## 4. Structured Output & Parameter Separation

`SQLGenerationResult` enforces strict Pydantic invariants:
- `status="success"`: Requires non-empty `sql_query` and separates user filters into `parameters` (`:start_date`, `:end_date`, `:aggregators`, `:min_open_balance`, etc.). Tenant identity remains strictly symbolic as `:tenant_id` (`metadata["required_server_parameters"] = ["tenant_id"]`) and is **rejected** if present inside `parameters`.
- `status="clarification_required"`: Enforces `sql_query is None` and `parameters == {}`, returning `ambiguities`, `warnings`, `interpreted_intent`, and `metadata["clarification_options"]`.

---

## 5. Known Limitations (Stage 2)

- Stage 2's static identifier check inspects CTEs, aliases, `FROM`/`JOIN` tables, qualified columns, and bind parameters, but is **not** a full PostgreSQL AST security parser (`sqlglot` AST allowlisting and RLS belong to Stage 3).
- `QuestionAnalyzer` handles deterministic English phrasing and explicit dates (`Month YYYY`, month ranges, ISO dates, relative `"right now"`). Multilingual translation/normalization and conversational multi-turn clarification state will be integrated when LLM adapters / LangGraph orchestration are added later.
- Generated queries are not executed or syntax-checked against live PostgreSQL inside Stage 2 (`execution_enabled = False`).

---

## 6. Connection to Stage 3 (Execution) & Stage 4 (Evaluation)

- **Stage 3 (Secure Execution)** will consume `SQLGenerationResult` (`status == "success"`), parse `sql_query` with a PostgreSQL AST validator (`docs/sql-security-policy.md`), inject the authenticated server `tenant_id` into `:tenant_id`, bind `parameters`, and execute inside a read-only transaction with statement timeouts and row limits.
- **Evaluation & Repair (Next Stage)** will inspect failed SQL execution diagnostics, ambiguous outputs, and result discrepancies using `schema_version`, `interpreted_intent`, `assumptions`, and token telemetry logged by Stage 2.

---

## 7. Free-Tier Optimization, `auto` Mode & Read-Only Verification Preview

- **`analysis_mode` (`"auto"` default, `"one_call"`, `"two_call"`)**: On deterministic-sufficient domain questions, `"auto"` uses `ContextAnalyzer.analyze_local()` + `SchemaVersionLocalCache` (1 LLM call for SQL generation only, saving ~50% requests and ~70% total tokens vs initial unoptimized 2-call baseline). When `analyze_local()` surfaces `AMBIGUOUS_JOIN_PATH::` ambiguities or returns empty tables despite detected domain cues, `"auto"` falls back automatically to the 2-call LLM `ContextAnalyzer.analyze()` path.
- **Bounded Transient Retries (`providers/retry.py`)**: Retries transient `500`/`502`/`503`/`504`, network failures, and temporary `429` up to 3 attempts per LLM call with jittered exponential backoff; daily quota exhaustion (`PER_DAY`) and client schema/auth errors fail immediately without retry waste.
- **SQLGlot AST + Read-Only PostgreSQL (`execution/`)**: Every generated query is AST-validated (`SELECT`/`WITH ... SELECT` only, tenant isolation across top-level/CTE/derived/inner-join scopes, `LIMIT <= 500`, parameter parity) before executing inside `SET TRANSACTION READ ONLY` with `statement_timeout = 10000` and mandatory `ROLLBACK`. Production deployment still requires provisioning a dedicated non-owner read-only database role (`READONLY_DATABASE_URL`) and PostgreSQL Row-Level Security (RLS).
