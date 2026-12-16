# RestroMind AI — Ingestion Architecture & Future API Contract

## 1. Modular Pipeline Architecture

Located in `backend/app/ingestion/`, completely decoupled from FastAPI or frontend UI:

1. `file_inspector.py`: Extension/size validation, SHA-256 hashing, sheet discovery, workbook variant detection.
2. `workbook_reader.py`: Reads Excel sheets via `openpyxl` + `pandas`, preserves Excel row numbers (`_source_row`), extracts `Summary` control targets and `Data_Quality_Report` / `Cleaning_Log` audit metadata, and strips presentation `Total`/banner rows cleanly.
3. `mapping.py`: Declarative `SHEET_SPECS` and header aliases supporting both cleaned (`snake_case`) and raw (`Title Case`) workbooks.
4. `normalizer.py`: Explicit date parsing (`DMY` / `STRICT`), `Decimal` quantization, identifier text normalization, controlled outlet aliases, and verbatim bank narration preservation.
5. `reference_resolver.py`: Deterministic master lookup (`Outlets` including single `CK`, `Vendors`, `Bank accounts`/`Payment channels`/`Cash handling accounts`), unresolved-reference collection, and audit review flags.
6. `validator.py`: Required-field, domain, duplicate business-key, and arithmetic tie-out checks producing `accepted`, `rejected`, `skipped`, and `flagged_for_review` counts.
7. `reconciler.py`: Compares calculated totals (in-memory during dry-run; SQL queries post-import) against all `Summary` sheet controls (34 checks).
8. `loader.py`: Dependency-ordered SQLAlchemy transactional persistence (`tenants` → `ingestion_batches` → masters → facts), tenant-scoped SHA-256 idempotency, and isolated post-rollback `failed` batch recording.
9. `pipeline.py` & `cli.py`: Orchestrates `dry_run` and approval-gated `import` modes, writing non-Git-tracked JSON/Markdown reports to `logs/ingestion_reports/` and any rejected records to `data/rejected/`.

## 2. Dependency-Aware Insertion Order
1. `tenants`
2. `ingestion_batches`
3. `outlets`
4. `vendors`
5. `bank_accounts`
6. `payment_channels`
7. `cash_handling_accounts`
8. `daily_sales`
9. `catering_invoices`
10. `aggregator_payouts`
11. `purchase_invoices`
12. `vendor_payable_snapshots`
13. `petty_cash_expenses`
14. `cash_upi_variances`
15. `bank_statement_transactions`

## 3. Idempotency & Transaction Safety
- **File Hash & Idempotency Key**: Each `import` computes SHA-256 (`source_file_hash`) and stores it (along with optional `idempotency_key`) inside `ingestion_batches.notes` for the tenant. Re-submitting an already-completed file hash raises `DuplicateBatchError` (or skips cleanly when `on_duplicate="skip"`).
- **Corrected Workbook Re-Imports**: A corrected file produces a new SHA-256 hash; master tables reuse existing rows by natural key without truncating tables. (If re-importing overlapping fact periods for a corrected file, a future Phase 2 upsert/supersede workflow per `ingestion_batch_id` should be used rather than deleting data.)
- **Transactional Rollback**: All inserts + post-import PostgreSQL reconciliation checks run inside a single `session.begin()` transaction. Any failure rolls back 100% of business rows, and `_record_failed_batch()` writes `status = 'failed'` + error summary in a separate transaction.

## 4. Conceptual Future API Contract (Not Yet Implemented)
The `IngestionPipeline` service is designed to back future FastAPI endpoints without duplicating business logic:

- `POST /api/v1/ingestions`: Accepts multipart workbook upload + `mode` (`dry_run` | `import`), `Idempotency-Key` header, and tenant auth context (JWT/API key mapped to `tenant_id`). Validates extension & upload size limit, enqueues background worker for large files, and returns `{batch_id, status, mode}`. Never exposes DB credentials.
- `GET /api/v1/ingestions/{batch_id}`: Returns tenant-scoped job status (`pending`, `processing`, `dry_run_passed`, `completed`, `failed`), row counts, and approval requirement state.
- `GET /api/v1/ingestions/{batch_id}/report`: Returns the structured JSON validation, unresolved-reference, review-flag, and reconciliation report; final `import` execution requires explicit approval confirmation (`approved=true` or dedicated `POST /api/v1/ingestions/{batch_id}/approve`).
