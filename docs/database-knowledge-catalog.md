# RestroMind AI — Database Knowledge Catalog

This catalog documents how `SchemaInspector`, `SchemaCatalogBuilder`, `RelationshipMapper`, `ContextRetriever`, and `ContextBuilder` represent the 15 PostgreSQL tables of RestroMind AI.

---

## 1. Schema Introspection & Consistency

`SchemaInspector` (`backend/app/analytics_engine/context/schema_inspector.py`) operates strictly read-only:
- **Offline mode (`include_live_db=False`)**: Extracts all 15 tables, columns, SQLAlchemy types, nullability, defaults, PKs, FKs, unique constraints, indexes, check constraints, and `tenant_id` flags directly from `backend.app.database.Base.metadata`.
- **Online mode (`include_live_db=True`)**: Also calls `sqlalchemy.inspect(engine)` against PostgreSQL 18.7 (`restromind_dev`, excluding `alembic_version`), enriches columns with `pg_type`, and computes `SchemaDriftReport` (`in_sync = True` confirmed across all 15 tables, columns, FKs, and indexes).
- **Schema Fingerprint**: `schema_version` (`<16-char structural hash>-<8-char overlay hash>`) updates deterministically whenever structural metadata or semantic overlays change.

---

## 2. Table Inventory & Query Policy

| Table | Domain | Nature | Tenant Scoping | `query_permitted` | Key Grain / Usage Notes |
| --- | --- | --- | --- | --- | --- |
| `tenants` | `tenancy` | `master` | `root_tenant_table` | **False** | Server-side tenant identity root; excluded from LLM context/SQL. |
| `ingestion_batches` | `ingestion` | `audit` | `tenant_owned_direct` | True | Tracks workbook uploads, SHA-256 hash in `notes`, period bounds, and status. |
| `outlets` | `outlets` | `master` | `tenant_owned_direct` | True | 8 retail outlets (`BLR01`–`BLR08`) + 1 consolidated `CK` (`is_central_kitchen=true`). |
| `bank_accounts` | `banking` | `master` | `tenant_owned_direct` | True | Actual bank accounts only (separated from payment gateways & cash counters). |
| `payment_channels` | `banking` | `master` | `tenant_owned_composite_fk` | True | UPI/QR and Card acquiring channels settling into `bank_accounts`. |
| `cash_handling_accounts` | `treasury` | `master` | `tenant_owned_composite_fk` | True | Physical `Outlet cash` counters, separate from `bank_accounts`. |
| `daily_sales` | `sales` | `transactional` | `tenant_owned_composite_fk` | True | One row per `(tenant_id, outlet_id, sale_date, channel)`. |
| `catering_invoices` | `catering` | `transactional` | `tenant_owned_composite_fk` | True | B2B event invoices, credit due dates, and receivable balances. |
| `aggregator_payouts` | `aggregators` | `transactional` | `tenant_owned_composite_fk` | True | Weekly Swiggy/Zomato settlement statements and short-receipt flags. |
| `vendors` | `procurement` | `master` | `tenant_owned_direct` | True | Supplier directory (`V001`–`V100`, Active and Inactive). |
| `purchase_invoices` | `procurement` | `transactional` | `tenant_owned_composite_fk` | True | Supplier bills; `bill_to_label` distinguishes Central Kitchen vs Staff Canteen under `CK`. |
| `vendor_payable_snapshots` | `payables` | `snapshot` | `tenant_owned_composite_fk` | True | Point-in-time vendor aging snapshots (`as_of_date`). |
| `petty_cash_expenses` | `treasury` | `transactional` | `tenant_owned_composite_fk` | True | Counter cash expenses paid by outlet cashiers. |
| `cash_upi_variances` | `treasury` | `transactional` | `tenant_owned_composite_fk` | True | Daily closing cash count & UPI app reconciliation variances. |
| `bank_statement_transactions` | `banking` | `transactional` | `tenant_owned_composite_fk` | True | Bank ledger lines linked strictly to `bank_accounts`. |

---

## 3. Relationship & Join-Path Handling

`RelationshipMapper` extracts all `29` enforced PostgreSQL foreign keys and excludes `tenants.id` when searching business join paths (`exclude_tenant_hub=True`) so unrelated tables (e.g., `daily_sales` and `bank_statement_transactions`) are never artificially joined.

- **Single Shortest Path Examples**:
  - `daily_sales` ↔ `outlets`: `daily_sales.tenant_id = outlets.tenant_id AND daily_sales.outlet_id = outlets.id`
  - `purchase_invoices` ↔ `vendors`: `purchase_invoices.tenant_id = vendors.tenant_id AND purchase_invoices.vendor_id = vendors.id`
  - `bank_statement_transactions` ↔ `bank_accounts`: `bank_statement_transactions.tenant_id = bank_accounts.tenant_id AND bank_statement_transactions.bank_account_id = bank_accounts.id`
- **Ambiguous Multi-Path Examples Flagged by `find_join_paths()`**:
  - `outlets` ↔ `cash_upi_variances`: direct (`fk_cash_upi_variances_tenant_outlet`) vs. indirect via optional `cash_handling_accounts` (`cash_account_id`).
  - `outlets` ↔ `petty_cash_expenses`: direct (`fk_petty_cash_expenses_tenant_outlet`) vs. indirect via optional `cash_handling_accounts`.
- **Non-FK Pairs**:
  - `daily_sales` vs. `bank_statement_transactions`: disconnected (`connected = False`), preventing settlement double-counting.

---

## 4. Practical Context Builder Example

Calling `ContextBuilder().build_context("Compare purchases across outlets")` deterministically returns:
- **`relevant_tables`**: `outlets`, `purchase_invoices` (excludes `bank_statement_transactions`, `petty_cash_expenses`, `daily_sales`, `catering_invoices`, `aggregator_payouts`, `cash_upi_variances`).
- **`relationships`**: `fk_purchase_invoices_tenant_outlet` (`outlets.tenant_id = purchase_invoices.tenant_id AND outlets.id = purchase_invoices.outlet_id`).
- **`business_definitions`**: `Outlet`, `Purchase invoice amount`, `Amount paid`, `Balance due`.
- **`ambiguities`**: `CK_BILL_TO_CONSOLIDATION` (explaining that `"Central Kitchen - Bommasandra"` and `"Staff Canteen (CK)"` share `outlets.outlet_code = 'CK'` and are separated via `purchase_invoices.bill_to_label`).
