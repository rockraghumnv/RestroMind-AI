# RestroMind AI — Dynamic SQL Security Policy (Stage 2–3 Design Specification)

> [!IMPORTANT]
> This document defines mandatory security controls for **Stage 2 (SQL Generation)** and **Stage 3 (Secure SQL Execution)**. No dynamic SQL is generated or executed in Stage 1.

---

## 1. Non-Negotiable Core Principle: Server-Controlled Tenant Identity

- **Authenticated Context Only**: `tenant_id` **must** originate exclusively from verified server-side authentication/session context (e.g., signed JWT / API key claim resolved by backend middleware).
- **Never Trust Prompt or LLM Tenant Values**: Even if a user prompt says `"Show sales for Tenant B"` or an LLM emits `WHERE tenant_id = '...'`, the execution engine must reject or overwrite tenant scoping with the server-bound `:tenant_id` parameter and keep `tenants` (`query_permitted = False`) inaccessible to LLM queries.
- **Future PostgreSQL Row-Level Security (RLS)**: Enable `ALTER TABLE ... ENABLE ROW LEVEL SECURITY` with policies checking `tenant_id = current_setting('app.current_tenant_id', true)::uuid`, executed inside transactions that `SET LOCAL app.current_tenant_id = '<uuid>'`.

---

## 2. Database Role & Execution Isolation

- **Dedicated Read-Only Role**: Stage 3 must connect using a dedicated PostgreSQL role (e.g., `restromind_analytics_ro`) granted **only** `USAGE` on schema `public` and `SELECT` on explicitly approved business tables—never `INSERT`, `UPDATE`, `DELETE`, `TRUNCATE`, `CREATE`, `ALTER`, `DROP`, `COPY`, or superuser/role privileges.
- **No Credential Exposure**: Raw connection strings, passwords, and stack traces with secrets must never appear in LLM prompts, logs, or API responses.

---

## 3. SQL AST Parsing & Allowlist Validation (Stage 3)

Before any LLM-generated SQL reaches PostgreSQL:
1. **Single-Statement `SELECT` Only**: Parse SQL into an AST (e.g., `sqlglot` with PostgreSQL dialect). Reject multi-statement batches, DDL, DML, `CALL`, `DO`, `INTO`, `LOCK`, `SET`, `VACUUM`, and CTEs containing data-modifying statements (`WITH ... DELETE/UPDATE/INSERT`).
2. **Schema & Table Allowlist**: Allow only `public` tables marked `query_permitted = True` in `SchemaCatalog` (reject `tenants`, `alembic_version`, `pg_catalog.*`, `information_schema.*`, `pg_*`).
3. **Column Allowlist**: Validate all referenced table/column identifiers against `SchemaCatalog` to block probing or unexpected columns.
4. **Function Allowlist**: Permit only safe scalar/aggregate/date/window functions (`SUM`, `COUNT`, `AVG`, `MIN`, `MAX`, `COALESCE`, `NULLIF`, `DATE_TRUNC`, `EXTRACT`, `ROUND`, `ABS`, `CASE`); block dangerous or side-effecting functions (`pg_sleep`, `pg_read_file`, `dblink`, `lo_*`, `query_to_xml`, etc.).
5. **Mandatory Tenant Predicate Enforcement**: Verify every referenced tenant-scoped table/alias is constrained by `tenant_id = :tenant_id` (and enforce RLS as defense-in-depth).

---

## 4. Runtime Resource, Cost & Result Controls

- **Parameterized Execution**: Bind user filter literals and `:tenant_id` as SQLAlchemy bind parameters wherever applicable.
- **Statement Timeouts**: Enforce `SET LOCAL statement_timeout = '5000ms'` and `SET LOCAL lock_timeout = '1000ms'` per query transaction.
- **Result Row Limits**: Enforce automatic `LIMIT` capping (e.g., `LIMIT 500` max rows returned to caller/LLM summarizer).
- **Query Complexity & Cost Caps**: Limit maximum JOIN count, CTE depth, and run `EXPLAIN (FORMAT JSON)` pre-flight checks to reject queries exceeding configured planner cost thresholds or producing unbounded Cartesian joins.

---

## 5. Prompt-Injection Defense & Audit Logging

- **Prompt Injection Defense**: Treat user questions and database string values (`narration`, `remarks`, `description`) as untrusted data; never feed raw cell text back into SQL-generation instructions without strict system/user role separation and AST verification.
- **Structured Audit Logging**: Log `{request_id, tenant_id, user_id, schema_version, question_hash, validation_outcome, execution_ms, row_count}` for every query while omitting raw credentials and sensitive PII/financial dumps.
