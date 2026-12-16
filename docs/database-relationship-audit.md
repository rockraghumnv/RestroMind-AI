# RestroMind AI — Database Schema, Relationship & Complex JOIN Audit

**Scope**: Comprehensive audit of all 15 SQLAlchemy 2.x models (`backend/app/database/`), Alembic revisions (`7bb816d23e37` and `7dc674d9b0b3`), live PostgreSQL 18.7 catalog (`restromind_dev`), multi-tenant foreign-key isolation, fan-out-safe analytical queries (`sql/analytical_queries.sql`), and query execution plans.

---

## 1. Schema & Catalog Audit Summary

### 1.1 Structural & Constraint Verification

| Audit Check | Outcome | Details |
| --- | --- | --- |
| **Table & Column Sync** | **Pass** | `alembic check` reports `No new upgrade operations detected.`; `sqlalchemy.inspect(engine)` confirms all 15 domain tables and columns match `Base.metadata`. |
| **Primary Keys** | **Pass** | All 15 tables use `UUID` primary keys (`id`) via `UUIDPrimaryKeyMixin`. |
| **Composite Tenant Foreign Keys** | **Pass** | All `29` foreign keys use `ON DELETE RESTRICT`; every tenant-scoped child reference uses composite `(tenant_id, <parent>_id)` referencing `(tenant_id, id)` on the parent. |
| **Python-Only Relationships (Missing DB FKs)** | **None Found** | Every SQLAlchemy `relationship()` maps to a real PostgreSQL foreign key constraint. |
| **ORM `back_populates` Symmetry** | **Fixed & Verified** | Audit detected one-sided `CashUpiVariance.payment_channel` (`back_populates=None`). Added symmetric `PaymentChannel.cash_upi_variances` (`back_populates="payment_channel"`) in `models_core.py` and `models_treasury.py` (Python-only change; 0 DDL drift). |
| **Monetary Data Types** | **Pass** | Zero `FLOAT` columns; all financial columns use `NUMERIC(14, 2)` or `NUMERIC(12, 2)`, and GST rates use `NUMERIC(6, 4)`. |
| **Nullability & Uniqueness Edge Cases** | **Pass** | `cash_handling_accounts` enforces `UNIQUE NULLS NOT DISTINCT (tenant_id, account_name, outlet_id)`; `bank_statement_transactions` uses partial unique index on `(tenant_id, bank_account_id, ref_no) WHERE ref_no IS NOT NULL` and `CHECK (NOT (withdrawal_dr IS NOT NULL AND deposit_cr IS NOT NULL))`. |
| **Direct `.tenant` ORM Navigation on Leaf Tables** | **Documented (No Blocker)** | Leaf tables (`daily_sales`, `catering_invoices`, `aggregator_payouts`, `purchase_invoices`, `vendor_payable_snapshots`, `petty_cash_expenses`, `cash_upi_variances`, `bank_statement_transactions`) enforce `tenant_id` FK at the DB level and navigate to `Tenant` via their parent (`outlet.tenant`, `vendor.tenant`, `bank_account.tenant`) or SQL `tenant_id` filters. |

### 1.2 Indexes Implemented & Applied (`7dc674d9b0b3`)

Following the initial audit, all 6 previously unindexed composite foreign keys plus 2 query-lookup indexes were added to the SQLAlchemy models and applied to `restromind_dev` via Alembic revision `7dc674d9b0b3_add_fk_and_lookup_indexes.py`:

1. `ix_cash_handling_accounts_tenant_outlet` on `cash_handling_accounts (tenant_id, outlet_id)`
2. `ix_cash_upi_variances_tenant_cash_account` on `cash_upi_variances (tenant_id, cash_account_id)`
3. `ix_cash_upi_variances_tenant_payment_channel` on `cash_upi_variances (tenant_id, payment_channel_id)`
4. `ix_payment_channels_tenant_settlement_bank` on `payment_channels (tenant_id, settlement_bank_account_id)`
5. `ix_petty_cash_expenses_tenant_cash_account` on `petty_cash_expenses (tenant_id, cash_account_id)`
6. `ix_vendor_payable_snapshots_tenant_batch` on `vendor_payable_snapshots (tenant_id, ingestion_batch_id)`
7. `ix_bank_statement_transactions_tenant_ref_no` (partial index `WHERE ref_no IS NOT NULL`) on `bank_statement_transactions (tenant_id, ref_no)` for cross-bank payment reference joins (`purchase_invoices.payment_ref = bank_statement_transactions.ref_no`).
8. `ix_petty_cash_expenses_tenant_date` on `petty_cash_expenses (tenant_id, expense_date)` for tenant-wide date-range petty cash queries.

Every foreign-key constraint across all 15 tables now has a leading index.

---

## 2. Complete Relationship Matrix

Every intended parent-child and cross-entity relationship was verified against `Base.metadata` and `pg_constraint`:

| Parent Table | Child Table | Join Key(s) | Cardinality | DB Foreign Key Name | Delete Rule |
| --- | --- | --- | --- | --- | --- |
| `tenants` | `ingestion_batches` | `id = tenant_id` | 1:N | `fk_ingestion_batches_tenant_id_tenants` | `RESTRICT` |
| `tenants` | `outlets` | `id = tenant_id` | 1:N | `fk_outlets_tenant_id_tenants` | `RESTRICT` |
| `tenants` | `bank_accounts` | `id = tenant_id` | 1:N | `fk_bank_accounts_tenant_id_tenants` | `RESTRICT` |
| `tenants` | `payment_channels` | `id = tenant_id` | 1:N | `fk_payment_channels_tenant_id_tenants` | `RESTRICT` |
| `tenants` | `cash_handling_accounts` | `id = tenant_id` | 1:N | `fk_cash_handling_accounts_tenant_id_tenants` | `RESTRICT` |
| `tenants` | `vendors` | `id = tenant_id` | 1:N | `fk_vendors_tenant_id_tenants` | `RESTRICT` |
| `tenants` | `daily_sales` | `id = tenant_id` | 1:N | `fk_daily_sales_tenant_id_tenants` | `RESTRICT` |
| `tenants` | `catering_invoices` | `id = tenant_id` | 1:N | `fk_catering_invoices_tenant_id_tenants` | `RESTRICT` |
| `tenants` | `aggregator_payouts` | `id = tenant_id` | 1:N | `fk_aggregator_payouts_tenant_id_tenants` | `RESTRICT` |
| `tenants` | `purchase_invoices` | `id = tenant_id` | 1:N | `fk_purchase_invoices_tenant_id_tenants` | `RESTRICT` |
| `tenants` | `vendor_payable_snapshots` | `id = tenant_id` | 1:N | `fk_vendor_payable_snapshots_tenant_id_tenants` | `RESTRICT` |
| `tenants` | `petty_cash_expenses` | `id = tenant_id` | 1:N | `fk_petty_cash_expenses_tenant_id_tenants` | `RESTRICT` |
| `tenants` | `cash_upi_variances` | `id = tenant_id` | 1:N | `fk_cash_upi_variances_tenant_id_tenants` | `RESTRICT` |
| `tenants` | `bank_statement_transactions` | `id = tenant_id` | 1:N | `fk_bank_statement_transactions_tenant_id_tenants` | `RESTRICT` |
| `bank_accounts` | `payment_channels` | `(tenant_id, id) = (tenant_id, settlement_bank_account_id)` | 1:N (nullable) | `fk_payment_channels_tenant_settlement_bank` | `RESTRICT` |
| `bank_accounts` | `bank_statement_transactions` | `(tenant_id, id) = (tenant_id, bank_account_id)` | 1:N | `fk_bank_statement_transactions_tenant_bank_account` | `RESTRICT` |
| `outlets` | `cash_handling_accounts` | `(tenant_id, id) = (tenant_id, outlet_id)` | 1:N (nullable) | `fk_cash_handling_accounts_tenant_outlet` | `RESTRICT` |
| `outlets` | `daily_sales` | `(tenant_id, id) = (tenant_id, outlet_id)` | 1:N | `fk_daily_sales_tenant_outlet` | `RESTRICT` |
| `outlets` | `catering_invoices` | `(tenant_id, id) = (tenant_id, outlet_id)` | 1:N | `fk_catering_invoices_tenant_outlet` | `RESTRICT` |
| `outlets` | `aggregator_payouts` | `(tenant_id, id) = (tenant_id, outlet_id)` | 1:N | `fk_aggregator_payouts_tenant_outlet` | `RESTRICT` |
| `outlets` | `purchase_invoices` | `(tenant_id, id) = (tenant_id, outlet_id)` | 1:N | `fk_purchase_invoices_tenant_outlet` | `RESTRICT` |
| `outlets` | `petty_cash_expenses` | `(tenant_id, id) = (tenant_id, outlet_id)` | 1:N | `fk_petty_cash_expenses_tenant_outlet` | `RESTRICT` |
| `outlets` | `cash_upi_variances` | `(tenant_id, id) = (tenant_id, outlet_id)` | 1:N | `fk_cash_upi_variances_tenant_outlet` | `RESTRICT` |
| `cash_handling_accounts` | `petty_cash_expenses` | `(tenant_id, id) = (tenant_id, cash_account_id)` | 1:N (nullable) | `fk_petty_cash_expenses_tenant_cash_account` | `RESTRICT` |
| `cash_handling_accounts` | `cash_upi_variances` | `(tenant_id, id) = (tenant_id, cash_account_id)` | 1:N (nullable) | `fk_cash_upi_variances_tenant_cash_account` | `RESTRICT` |
| `payment_channels` | `cash_upi_variances` | `(tenant_id, id) = (tenant_id, payment_channel_id)` | 1:N (nullable) | `fk_cash_upi_variances_tenant_payment_channel` | `RESTRICT` |
| `vendors` | `purchase_invoices` | `(tenant_id, id) = (tenant_id, vendor_id)` | 1:N | `fk_purchase_invoices_tenant_vendor` | `RESTRICT` |
| `vendors` | `vendor_payable_snapshots` | `(tenant_id, id) = (tenant_id, vendor_id)` | 1:N | `fk_vendor_payable_snapshots_tenant_vendor` | `RESTRICT` |
| `ingestion_batches` | `vendor_payable_snapshots` | `(tenant_id, id) = (tenant_id, ingestion_batch_id)` | 1:N (nullable) | `fk_vendor_payable_snapshots_tenant_batch` | `RESTRICT` |

### Soft / Reconciliation Join Paths (Intentionally Without Hard FKs)
- `purchase_invoices.payment_ref = bank_statement_transactions.ref_no` (within `tenant_id`): soft link because `10` paid/part-paid workbook invoices have `payment_ref = NULL` and `4` bank disbursements are multi-invoice batches.
- `bank_statement_transactions.narration` contains `aggregator_payouts.utr` and `outlets.upi_mid` / `outlets.card_mid`: soft text reconciliation, kept free of hard FKs because pending payouts have `utr = NULL` and bank narrations can be truncated.

---

## 3. Accounting Separation & Fan-Out Prevention Rules

1. **Preventing Cartesian Fan-Out**: Outlet-level fact tables (`daily_sales`, `catering_invoices`, `aggregator_payouts`, `purchase_invoices`, `petty_cash_expenses`, `cash_upi_variances`) are 1:N children of `outlets`. Directly joining two or more of them before `SUM()` multiplies row counts. Every analytical query in `sql/analytical_queries.sql` pre-aggregates each fact table in its own CTE keyed by `(tenant_id, outlet_id)` (or `(tenant_id, vendor_id)`) before `LEFT JOIN`ing to dimensions.
2. **Tables Included in Outlet-Level Comprehensive Report (`q8_comprehensive_outlet_financial_report`)**:
   - `tenants`, `outlets`, `daily_sales`, `catering_invoices`, `aggregator_payouts`, `purchase_invoices`, `petty_cash_expenses`, `cash_upi_variances`.
   - Verified with synthetic BLR01 data (`3` sales = `6000.00`, `4` purchases = `2600.00`, `2` petty cash = `300.00`): exact totals returned with zero multiplication.
3. **Tables Reported Separately (`q9_tenant_treasury_bank_summary`, `q3_tenant_vendor_invoices_vs_snapshots`)**:
   - `bank_accounts`, `payment_channels`, `bank_statement_transactions`: tenant/bank-account grain, not outlet grain. Bank credits (UPI/card/Swiggy/Zomato/catering/cash deposits) are **settlements of prior sales or receivables**, never additional revenue.
   - `vendors`, `vendor_payable_snapshots`, `ingestion_batches`: vendor-level point-in-time snapshot grain (`as_of_date = 2026-11-30`), reconciled against pre-aggregated `purchase_invoices` per vendor.
   - `catering_invoices` vs `daily_sales` (`channel = 'Catering'`): `daily_sales` records POS/daily sales revenue recognition (`total_billed`), whereas `catering_invoices` tracks B2B invoicing, credit terms, receipts, and receivable balances. They must never be summed together as double revenue.

---

## 4. Query Performance, Indexes & `EXPLAIN` Observations

- **Observed PostgreSQL `EXPLAIN` Plans**:
  - `q3_tenant_vendor_invoices_vs_snapshots` and `q8_comprehensive_outlet_financial_report` both execute `Index Scan` + `GroupAggregate` on `tenant_id`-leading composite indexes (`uq_outlets_tenant_code`, `uq_daily_sales_tenant_outlet_date_channel`, `ix_catering_invoices_tenant_outlet`, `ix_aggregator_payouts_tenant_outlet`, `ix_purchase_invoices_tenant_outlet`, `ix_petty_cash_expenses_tenant_outlet_date`, `uq_cash_upi_variances_tenant_outlet_date`, `uq_vendors_tenant_code`, `uq_purchase_invoices_tenant_vendor_inv_no`, `uq_vendor_payable_snapshots_tenant_vendor_date_sheet`, `uq_ingestion_batches_tenant_id_id`).
- **Date-Range Filtering Indexes**:
  - Present on `daily_sales (tenant_id, sale_date)`, `catering_invoices (tenant_id, due_date)`, `aggregator_payouts (tenant_id, payout_date)`, `purchase_invoices (tenant_id, invoice_date)`, `vendor_payable_snapshots (tenant_id, as_of_date)`, `petty_cash_expenses (tenant_id, outlet_id, expense_date)`, `cash_upi_variances (tenant_id, variance_date)`, `bank_statement_transactions (tenant_id, bank_account_id, txn_date)`, `ingestion_batches (tenant_id, imported_at)`.
- **SQLAlchemy Eager Loading**:
  - Verified with `selectinload` (for 1:N collections like `Tenant.outlets -> Outlet.daily_sales`) and `joinedload` (for M:1 parents like `CashUpiVariance.payment_channel -> PaymentChannel.settlement_bank_account`) in `tests/test_database_relationships.py`.
- **PostgreSQL Test Environment Note**:
  - Role `restromind_app` has `rolsuper = False` and `rolcreatedb = False`, so creating a separate `restromind_test` database was not possible under current role privileges. All live PostgreSQL integration tests run inside rolled-back transactions on `restromind_dev` (`0` committed rows left across all 15 tables).
  - `tenant_id` and composite FKs enforce structural integrity; PostgreSQL Row-Level Security (RLS) remains a required future security layer.
