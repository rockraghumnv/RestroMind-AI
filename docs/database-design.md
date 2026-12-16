# RestroMind AI — Phase 1 Database Design

This document describes the relational PostgreSQL schema, SQLAlchemy 2.x ORM models, multi-tenant isolation model, and workbook-to-table mapping for **Phase 1** of RestroMind AI (`data/processed/restaurant_cleaned_v2.xlsx`).

---

## 1. Multi-Tenant Architecture & Isolation Strategy

### Tenant Ownership Classification

| Classification | Tables | Notes |
| --- | --- | --- |
| **Root Tenant Entity** | `tenants` | Platform-level organization table (`UUID` primary key). |
| **Tenant-Owned Operational & Reference Tables** | `ingestion_batches`, `outlets`, `bank_accounts`, `payment_channels`, `cash_handling_accounts`, `daily_sales`, `catering_invoices`, `aggregator_payouts`, `vendors`, `purchase_invoices`, `vendor_payable_snapshots`, `petty_cash_expenses`, `cash_upi_variances`, `bank_statement_transactions` | Every table carries `tenant_id UUID NOT NULL` referencing `tenants.id`. |
| **Global / Shared Reference Tables** | *(None in Phase 1)* | All operational and master entities in Phase 1 are scoped per tenant so restaurants never share outlets, vendors, or bank accounts implicitly. |

### Cross-Tenant Integrity Guarantees

- **Composite Unique Keys & Composite Foreign Keys**: Parent tables (`ingestion_batches`, `outlets`, `bank_accounts`, `payment_channels`, `cash_handling_accounts`, `vendors`) define `UNIQUE (tenant_id, id)`. Child tables enforce `FOREIGN KEY (tenant_id, <parent>_id) REFERENCES <parent>(tenant_id, id) ON DELETE RESTRICT`. This makes it impossible at the PostgreSQL constraint level to link a child row from Tenant A to a parent row from Tenant B.
- **Tenant-Aware Uniqueness & Indexing**: All business identifiers (`outlet_code`, `vendor_code`, `invoice_no`, `settlement_id`, `vendor_invoice_no`, `ref_no`) are unique **per tenant** (`(tenant_id, ...)`), never globally across tenants.

> [!IMPORTANT]
> **Future Security Requirement — PostgreSQL Row-Level Security (RLS):**
> `tenant_id` columns and composite foreign keys prevent accidental cross-tenant joins, but **`tenant_id` alone does not provide complete tenant isolation** against application-layer query omissions or shared database credentials. PostgreSQL Row-Level Security (`ENABLE ROW LEVEL SECURITY` + `CREATE POLICY` bound to `current_setting('app.current_tenant_id', true)::uuid`) must be implemented in a subsequent security phase before serving multi-tenant API traffic.

---

## 2. Entity-Relationship Diagram (Mermaid)

Every operational and reference table below belongs to a single `tenants` record via `tenant_id` (and composite `(tenant_id, <parent>_id)` foreign keys). `bank_accounts`, `payment_channels`, and `cash_handling_accounts` are explicitly separated.

```mermaid
erDiagram
    tenants {
        uuid id PK
        varchar tenant_code UK
        varchar name
    }
    ingestion_batches {
        uuid id PK
        uuid tenant_id FK
        varchar source_name
        timestamptz imported_at
    }
    outlets {
        uuid id PK
        uuid tenant_id FK
        varchar outlet_code UK
        varchar outlet_name UK
        boolean is_central_kitchen
    }
    bank_accounts {
        uuid id PK
        uuid tenant_id FK
        varchar account_name UK
        numeric opening_balance
    }
    payment_channels {
        uuid id PK
        uuid tenant_id FK
        uuid settlement_bank_account_id FK
        varchar channel_name UK
        boolean is_settlement_source
    }
    cash_handling_accounts {
        uuid id PK
        uuid tenant_id FK
        uuid outlet_id FK
        varchar account_name
    }
    daily_sales {
        uuid id PK
        uuid tenant_id FK
        uuid outlet_id FK
        date sale_date
        varchar channel
        numeric net_sales
    }
    catering_invoices {
        uuid id PK
        uuid tenant_id FK
        uuid outlet_id FK
        varchar invoice_no UK
        numeric invoice_total
    }
    aggregator_payouts {
        uuid id PK
        uuid tenant_id FK
        uuid outlet_id FK
        varchar settlement_id UK
        numeric payout_expected
    }
    vendors {
        uuid id PK
        uuid tenant_id FK
        varchar vendor_code UK
        varchar vendor_name
    }
    purchase_invoices {
        uuid id PK
        uuid tenant_id FK
        uuid vendor_id FK
        uuid outlet_id FK
        varchar bill_to_label
        varchar payment_ref
    }
    vendor_payable_snapshots {
        uuid id PK
        uuid tenant_id FK
        uuid vendor_id FK
        uuid ingestion_batch_id FK
        date as_of_date
        numeric outstanding_amount
    }
    petty_cash_expenses {
        uuid id PK
        uuid tenant_id FK
        uuid outlet_id FK
        uuid cash_account_id FK
        date expense_date
        numeric amount
    }
    cash_upi_variances {
        uuid id PK
        uuid tenant_id FK
        uuid outlet_id FK
        uuid cash_account_id FK
        uuid payment_channel_id FK
        date variance_date
        numeric net_difference
    }
    bank_statement_transactions {
        uuid id PK
        uuid tenant_id FK
        uuid bank_account_id FK
        date txn_date
        varchar ref_no
        numeric balance
    }

    tenants ||--o{ ingestion_batches : "owns (tenant_id)"
    tenants ||--o{ outlets : "owns (tenant_id)"
    tenants ||--o{ bank_accounts : "owns (tenant_id)"
    tenants ||--o{ payment_channels : "owns (tenant_id)"
    tenants ||--o{ cash_handling_accounts : "owns (tenant_id)"
    tenants ||--o{ vendors : "owns (tenant_id)"
    tenants ||--o{ daily_sales : "scopes (tenant_id)"
    tenants ||--o{ catering_invoices : "scopes (tenant_id)"
    tenants ||--o{ aggregator_payouts : "scopes (tenant_id)"
    tenants ||--o{ purchase_invoices : "scopes (tenant_id)"
    tenants ||--o{ vendor_payable_snapshots : "scopes (tenant_id)"
    tenants ||--o{ petty_cash_expenses : "scopes (tenant_id)"
    tenants ||--o{ cash_upi_variances : "scopes (tenant_id)"
    tenants ||--o{ bank_statement_transactions : "scopes (tenant_id)"

    bank_accounts ||--o{ payment_channels : "settles_into (optional)"
    bank_accounts ||--o{ bank_statement_transactions : "records_ledger"

    outlets ||--o{ cash_handling_accounts : "holds_cash (optional)"
    outlets ||--o{ daily_sales : "generates"
    outlets ||--o{ catering_invoices : "bills"
    outlets ||--o{ aggregator_payouts : "receives_payouts"
    outlets ||--o{ purchase_invoices : "billed_to (incl CK)"
    outlets ||--o{ petty_cash_expenses : "incurs"
    outlets ||--o{ cash_upi_variances : "reconciles"

    cash_handling_accounts ||--o{ petty_cash_expenses : "funds (optional)"
    cash_handling_accounts ||--o{ cash_upi_variances : "counted_in (optional)"
    payment_channels ||--o{ cash_upi_variances : "matched_with (optional)"

    vendors ||--o{ purchase_invoices : "issues"
    vendors ||--o{ vendor_payable_snapshots : "summarized_in"
    ingestion_batches ||--o{ vendor_payable_snapshots : "imports (optional)"
```

> See [database-relationship-audit.md](file:///home/raghu/Desktop/projects/RestroMind-AI/docs/database-relationship-audit.md) for the complete foreign-key relationship matrix, fan-out prevention rules, `EXPLAIN` query plans, and follow-up index recommendations.

---

## 3. Worksheet-to-Table Mapping (`restaurant_cleaned_v2.xlsx`)

All 15 worksheets in `data/processed/restaurant_cleaned_v2.xlsx` were inspected:

| # | Worksheet | Source Rows | Target PostgreSQL Table(s) | Mapping & Handling Notes |
| --- | --- | --- | --- | --- |
| 1 | `Readme` | 18 | *(Not persisted)* | Reference metadata describing workbook period (`2026-09-01` to `2026-11-30`), INR currency, and known raw-data quirks. |
| 2 | `Summary` | 44 | *(Not persisted — compute via SQL views)* | Presentation summary (monthly net sales by outlet/channel, purchases by location, open balances). Derived from base tables via SQL aggregation. |
| 3 | `Outlets` | 9 | `outlets` | 8 retail outlets (`BLR01`–`BLR08`) + 1 `CK` (`Central Kitchen`, `is_central_kitchen = true`). IDs (`swiggy_restaurant_id`, `zomato_restaurant_id`, `upi_mid`, `card_mid`) stored as `VARCHAR(50)`. |
| 4 | `Daily sales` | 2,946 | `daily_sales` | One row per `(tenant_id, outlet_id, sale_date, channel)`. Preserves POS gross, discounts, loyalty, net, 5% GST, total billed, payment split, and aggregator fees. |
| 5 | `Catering invoices` | 34 | `catering_invoices` | Corporate/event catering invoices linked to `outlets` via `billed_by_outlet`; preserves `billed_by_outlet_label`, client, pax, GST, due date, and receipts. |
| 6 | `Aggregator payouts` | 208 | `aggregator_payouts` | Weekly Swiggy/Zomato settlement statements linked to `outlets` via `(aggregator, restaurant_id)` lookup against `outlets`. Preserves UTR and short-receipt remarks. |
| 7 | `Vendors` | 100 | `vendors` | 100 vendor master rows (50 Active, 50 Inactive) keyed by `(tenant_id, vendor_code)`. Preserves masked phone/account numbers and nullable `gstin`/`onboarded_on`. |
| 8 | `Purchase invoices` | 150 | `purchase_invoices` | Linked to `vendors` and `outlets`. Both `"Central Kitchen - Bommasandra"` (31 rows) and `"Staff Canteen (CK)"` (12 rows) link to the single `CK` outlet while preserving `bill_to_label`. |
| 9 | `Vendor payables` | 50 | `vendor_payable_snapshots` | Preserves the imported `2026-11-30` aging snapshot with `tenant_id`, `vendor_id`, `as_of_date`, `outstanding_amount`, aging buckets, and `ingestion_batch_id` / source metadata. |
| 10 | `Petty cash` | 218 | `petty_cash_expenses` | Small counter cash purchases linked to `outlets` and optionally `cash_handling_accounts`. Converts `bill_available` (`Yes`/`No`) to `BOOLEAN`. |
| 11 | `Cash-UPI variance` | 159 | `cash_upi_variances` | Daily closing reconciliation discrepancies keyed by `(tenant_id, outlet_id, variance_date)` and optionally linked to `cash_handling_accounts` and `payment_channels`. |
| 12 | `Bank accounts` | 4 | `bank_accounts`, `payment_channels`, `cash_handling_accounts` | Row 1 (`Main operating account`, HDFC) → `bank_accounts`. Rows 2–3 (`UPI / QR collections`, `Card machines`) → `payment_channels`. Row 4 (`Outlet cash`) → `cash_handling_accounts`. |
| 13 | `Bank statement` | 2,087 | `bank_statement_transactions` | Linked **only** to `bank_accounts` (`Main operating account`). Preserves `OPENING BALANCE` row (`is_opening_balance = true`, `ref_no = NULL`, `balance = 4500000.00`), narration, `ref_no`, and `line_sequence`. |
| 14 | `Data_Quality_Report` | 11 | *(Not persisted)* | Preprocessing audit report confirming 0 exact duplicates and structural cleaning status across the 11 data sheets. |
| 15 | `Cleaning_Log` | 32 | *(Not persisted)* | Preprocessing audit log (e.g., removal of `Vendor payables` presentation `Total` row, date normalization, identifier text conversion). |

---

## 4. Detailed Table Specifications

All monetary columns use `NUMERIC(14, 2)` (or `NUMERIC(12, 2)` for `rate_per_plate`); tax rate uses `NUMERIC(6, 4)`. `FLOAT` is never used.

### 4.1 `tenants`
- **Purpose**: Root multi-tenant organization table.
- **Columns**:
  - `id` (`UUID`, PK)
  - `tenant_code` (`VARCHAR(50)`, NOT NULL, UNIQUE)
  - `name` (`VARCHAR(200)`, NOT NULL)
  - `base_currency` (`VARCHAR(10)`, NOT NULL, default `'INR'`)
  - `is_active` (`BOOLEAN`, NOT NULL, default `true`)
  - `created_at`, `updated_at` (`TIMESTAMPTZ`, NOT NULL)

### 4.2 `ingestion_batches`
- **Purpose**: Tracks file/workbook imports and provides provenance for point-in-time snapshots.
- **Columns**: `id` (`UUID`, PK), `tenant_id` (`UUID`, FK → `tenants.id`), `source_name` (`VARCHAR(255)`), `source_type` (`VARCHAR(50)`), `period_start` (`DATE`), `period_end` (`DATE`), `status` (`VARCHAR(30)`), `notes` (`TEXT`), `imported_at` (`TIMESTAMPTZ`).
- **Constraints & Indexes**: `UQ(tenant_id, id)`, `IX(tenant_id, imported_at)`.

### 4.3 `outlets`
- **Purpose**: Master directory of retail outlets and the single Central Kitchen (`CK`).
- **Columns**: `id` (`UUID`, PK), `tenant_id` (`UUID`, FK), `outlet_code` (`VARCHAR(30)`), `outlet_name` (`VARCHAR(120)`), `address` (`TEXT`), `format` (`VARCHAR(80)`), `seats` (`INTEGER`, nullable), `swiggy_restaurant_id` (`VARCHAR(50)`, nullable), `zomato_restaurant_id` (`VARCHAR(50)`, nullable), `upi_mid` (`VARCHAR(50)`, nullable), `card_mid` (`VARCHAR(50)`, nullable), `outlet_manager` (`VARCHAR(120)`), `cashiers` (`TEXT`, nullable), `pos_system` (`VARCHAR(60)`, nullable), `is_central_kitchen` (`BOOLEAN`), `created_at`, `updated_at` (`TIMESTAMPTZ`).
- **Constraints**: `UQ(tenant_id, id)`, `UQ(tenant_id, outlet_code)`, `UQ(tenant_id, outlet_name)`, `UQ(tenant_id, swiggy_restaurant_id)`, `UQ(tenant_id, zomato_restaurant_id)`, `UQ(tenant_id, upi_mid)`, `UQ(tenant_id, card_mid)`, `CHECK(seats IS NULL OR seats >= 0)`.

### 4.4 `bank_accounts`
- **Purpose**: Stores **actual bank accounts** only (never payment gateways or cash counters).
- **Columns**: `id` (`UUID`, PK), `tenant_id` (`UUID`, FK), `account_name` (`VARCHAR(120)`), `bank_name` (`VARCHAR(120)`), `branch` (`VARCHAR(150)`), `account_number_masked` (`VARCHAR(50)`), `ifsc_code` (`VARCHAR(20)`), `account_type` (`VARCHAR(60)`), `used_for` (`TEXT`), `opening_balance` (`NUMERIC(14,2)`), `opening_balance_date` (`DATE`), `is_active` (`BOOLEAN`), `created_at`, `updated_at` (`TIMESTAMPTZ`).
- **Constraints**: `UQ(tenant_id, id)`, `UQ(tenant_id, account_name)`.

### 4.5 `payment_channels`
- **Purpose**: Stores electronic collection/acquiring methods (`UPI / QR collections`, `Card machines`) separated from `bank_accounts`.
- **Columns**: `id` (`UUID`, PK), `tenant_id` (`UUID`, FK), `settlement_bank_account_id` (`UUID`, nullable composite FK → `bank_accounts`), `channel_name` (`VARCHAR(120)`), `provider_name` (`VARCHAR(120)`), `channel_type` (`VARCHAR(60)`), `settlement_cycle_notes` (`TEXT`), `is_settlement_source` (`BOOLEAN`, default `true`), `is_active` (`BOOLEAN`), `created_at`, `updated_at` (`TIMESTAMPTZ`).
- **Constraints & Indexes**: `UQ(tenant_id, id)`, `UQ(tenant_id, channel_name)`, composite FK `(tenant_id, settlement_bank_account_id)`, `IX(tenant_id, settlement_bank_account_id)`.

### 4.6 `cash_handling_accounts`
- **Purpose**: Represents physical outlet cash-handling accounts/locations (`Outlet cash` / `Cash counter`).
- **Columns**: `id` (`UUID`, PK), `tenant_id` (`UUID`, FK), `outlet_id` (`UUID`, nullable composite FK → `outlets`), `account_name` (`VARCHAR(120)`), `custodian_type` (`VARCHAR(80)`), `location_scope` (`VARCHAR(120)`), `account_type` (`VARCHAR(60)`), `used_for` (`TEXT`), `opening_balance` (`NUMERIC(14,2)`), `is_active` (`BOOLEAN`), `created_at`, `updated_at` (`TIMESTAMPTZ`).
- **Constraints & Indexes**: `UQ(tenant_id, id)`, `UNIQUE NULLS NOT DISTINCT (tenant_id, account_name, outlet_id)`, `IX(tenant_id, outlet_id)`.

### 4.7 `daily_sales`
- **Purpose**: Daily POS sales per outlet and channel (`Dine-in`, `Takeaway`, `Swiggy`, `Zomato`, `Catering`).
- **Columns**: `id` (`UUID`, PK), `tenant_id` (`UUID`, FK), `outlet_id` (`UUID`, composite FK → `outlets`), `sale_date` (`DATE`), `day_of_week` (`VARCHAR(10)`), `sales_month` (`VARCHAR(20)`), `channel` (`VARCHAR(40)`), `orders_count` (`INTEGER`), `gross_sales`, `discounts`, `loyalty_redeemed`, `net_sales`, `gst_at_5_percent`, `total_billed`, `cash_amount`, `upi_amount`, `card_amount`, `collected_by_aggregator_on_credit`, `aggregator_commission`, `gst_on_commission`, `penalties` (all `NUMERIC(14,2)`), `created_at`, `updated_at` (`TIMESTAMPTZ`).
- **Constraints & Indexes**: `UQ(tenant_id, outlet_id, sale_date, channel)`, `CHECK(orders_count >= 0)`, `IX(tenant_id, sale_date)`, `IX(tenant_id, channel)`.

### 4.8 `catering_invoices`
- **Purpose**: Corporate and event catering invoices and collection tracking.
- **Columns**: `id` (`UUID`, PK), `tenant_id` (`UUID`, FK), `outlet_id` (`UUID`, composite FK → `outlets`), `invoice_no` (`VARCHAR(60)`), `invoice_date` (`DATE`), `event_date` (`DATE`), `client_name` (`VARCHAR(200)`), `billed_by_outlet_label` (`VARCHAR(120)`), `pax` (`INTEGER`), `rate_per_plate` (`NUMERIC(12,2)`), `gross_amount`, `discount_amount`, `net_amount`, `gst_at_5_percent`, `invoice_total` (`NUMERIC(14,2)`), `credit_days` (`INTEGER`), `due_date` (`DATE`), `amount_received` (`NUMERIC(14,2)`), `received_on` (`DATE`, nullable), `balance` (`NUMERIC(14,2)`), `status` (`VARCHAR(40)`), `created_at`, `updated_at`.
- **Constraints & Indexes**: `UQ(tenant_id, invoice_no)`, `CHECK(pax > 0)`, `CHECK(credit_days >= 0)`, `IX(tenant_id, outlet_id)`, `IX(tenant_id, status)`, `IX(tenant_id, due_date)`.

### 4.9 `aggregator_payouts`
- **Purpose**: Weekly Swiggy/Zomato settlement statements and bank reconciliation status.
- **Columns**: `id` (`UUID`, PK), `tenant_id` (`UUID`, FK), `outlet_id` (`UUID`, composite FK → `outlets`), `settlement_id` (`VARCHAR(80)`), `aggregator` (`VARCHAR(40)`), `restaurant_id` (`VARCHAR(50)`), `period_from` (`DATE`), `period_to` (`DATE`), `orders_count` (`INTEGER`), `net_order_value`, `commission`, `gst_on_commission_18_percent`, `penalties`, `ads_promotions`, `tds_194_o`, `payout_expected` (`NUMERIC(14,2)`), `payout_date` (`DATE`), `amount_received` (`NUMERIC(14,2)`, nullable), `utr` (`VARCHAR(80)`, nullable), `difference` (`NUMERIC(14,2)`, nullable), `status` (`VARCHAR(50)`), `remarks` (`TEXT`, nullable), `created_at`, `updated_at`.
- **Constraints & Indexes**: `UQ(tenant_id, settlement_id)`, `UQ(tenant_id, aggregator, restaurant_id, period_from, period_to)`, `CHECK(orders_count >= 0)`, `IX(tenant_id, outlet_id)`, `IX(tenant_id, payout_date)`, `IX(tenant_id, status)`, `IX(tenant_id, utr)`.

### 4.10 `vendors`
- **Purpose**: Vendor master table (active and inactive suppliers).
- **Columns**: `id` (`UUID`, PK), `tenant_id` (`UUID`, FK), `vendor_code` (`VARCHAR(30)`), `vendor_name` (`VARCHAR(255)`), `category` (`VARCHAR(100)`), `status` (`VARCHAR(30)`), `gstin` (`VARCHAR(20)`, nullable), `area` (`VARCHAR(120)`), `credit_days` (`INTEGER`), `contact_person` (`VARCHAR(120)`), `phone` (`VARCHAR(30)`), `bank_name` (`VARCHAR(120)`), `account_number_masked` (`VARCHAR(50)`), `onboarded_on` (`DATE`, nullable), `created_at`, `updated_at`.
- **Constraints & Indexes**: `UQ(tenant_id, id)`, `UQ(tenant_id, vendor_code)`, `CHECK(credit_days >= 0)`, `IX(tenant_id, status)`, `IX(tenant_id, category)`.

### 4.11 `purchase_invoices`
- **Purpose**: Vendor purchase bills for outlets, Central Kitchen, and Staff Canteen.
- **Columns**: `id` (`UUID`, PK), `tenant_id` (`UUID`, FK), `vendor_id` (`UUID`, composite FK → `vendors`), `outlet_id` (`UUID`, composite FK → `outlets`), `vendor_invoice_no` (`VARCHAR(80)`), `invoice_date` (`DATE`), `vendor_name_as_on_bill` (`VARCHAR(255)`), `vendor_gstin` (`VARCHAR(20)`, nullable), `bill_to_label` (`VARCHAR(120)`), `category` (`VARCHAR(100)`), `description` (`TEXT`), `taxable_value` (`NUMERIC(14,2)`), `gst_rate` (`NUMERIC(6,4)`), `cgst`, `sgst`, `igst`, `invoice_total` (`NUMERIC(14,2)`), `due_date` (`DATE`), `amount_paid`, `balance_due` (`NUMERIC(14,2)`), `payment_status` (`VARCHAR(40)`), `payment_ref` (`VARCHAR(80)`, nullable), `created_at`, `updated_at`.
- **Constraints & Indexes**: `UQ(tenant_id, vendor_id, vendor_invoice_no)`, `IX(tenant_id, invoice_date)`, `IX(tenant_id, outlet_id)`, `IX(tenant_id, payment_status)`, `IX(tenant_id, payment_ref)`.

### 4.12 `vendor_payable_snapshots`
- **Purpose**: Preserves imported point-in-time vendor aging snapshots (e.g., `2026-11-30`) with source/batch provenance.
- **Columns**: `id` (`UUID`, PK), `tenant_id` (`UUID`, FK), `vendor_id` (`UUID`, composite FK → `vendors`), `ingestion_batch_id` (`UUID`, nullable composite FK → `ingestion_batches`), `source_sheet` (`VARCHAR(100)`), `source_file` (`VARCHAR(255)`, nullable), `as_of_date` (`DATE`), `vendor_name_snapshot` (`VARCHAR(255)`), `category_snapshot` (`VARCHAR(100)`), `credit_days_snapshot` (`INTEGER`), `no_of_bills` (`INTEGER`), `invoiced_amount`, `paid_amount`, `outstanding_amount`, `not_yet_due`, `overdue_1_30_days`, `overdue_31_60_days`, `overdue_61_90_days`, `overdue_90_plus_days` (all `NUMERIC(14,2)`), `created_at`, `updated_at`.
- **Constraints & Indexes**: `UQ(tenant_id, vendor_id, as_of_date, source_sheet)`, `CHECK(no_of_bills >= 0)`, `CHECK(credit_days_snapshot >= 0)`, `IX(tenant_id, as_of_date)`, `IX(tenant_id, ingestion_batch_id)`.

### 4.13 `petty_cash_expenses`
- **Purpose**: Counter-cash purchases made by outlet cashiers before bank cash deposits.
- **Columns**: `id` (`UUID`, PK), `tenant_id` (`UUID`, FK), `outlet_id` (`UUID`, composite FK → `outlets`), `cash_account_id` (`UUID`, nullable composite FK → `cash_handling_accounts`), `expense_date` (`DATE`), `outlet_name_label` (`VARCHAR(120)`), `item` (`VARCHAR(200)`), `paid_to` (`VARCHAR(200)`, nullable), `amount` (`NUMERIC(14,2)`), `bill_available` (`BOOLEAN`), `paid_by_cashier` (`VARCHAR(120)`), `created_at`, `updated_at`.
- **Constraints & Indexes**: `CHECK(amount >= 0)`, `IX(tenant_id, outlet_id, expense_date)`, `IX(tenant_id, expense_date)`, `IX(tenant_id, cash_account_id)`.

### 4.14 `cash_upi_variances`
- **Purpose**: Daily closing cash counts and UPI payment-app report variances vs. POS totals.
- **Columns**: `id` (`UUID`, PK), `tenant_id` (`UUID`, FK), `outlet_id` (`UUID`, composite FK → `outlets`), `cash_account_id` (`UUID`, nullable composite FK → `cash_handling_accounts`), `payment_channel_id` (`UUID`, nullable composite FK → `payment_channels`), `variance_date` (`DATE`), `outlet_name_label` (`VARCHAR(120)`), `cashier` (`VARCHAR(120)`), `cash_as_per_pos`, `upi_as_per_pos`, `cash_counted_at_closing`, `upi_as_per_payment_app_report`, `cash_difference`, `upi_difference`, `net_difference` (`NUMERIC(14,2)`), `cashier_remarks` (`TEXT`, nullable), `created_at`, `updated_at`.
- **Constraints & Indexes**: `UQ(tenant_id, outlet_id, variance_date)`, `IX(tenant_id, variance_date)`, `IX(tenant_id, cash_account_id)`, `IX(tenant_id, payment_channel_id)`.

### 4.15 `bank_statement_transactions`
- **Purpose**: Bank statement ledger transactions linked **strictly** to `bank_accounts`.
- **Columns**: `id` (`UUID`, PK), `tenant_id` (`UUID`, FK), `bank_account_id` (`UUID`, composite FK → `bank_accounts`), `txn_date` (`DATE`), `value_date` (`DATE`), `narration` (`TEXT`), `ref_no` (`VARCHAR(100)`, nullable), `withdrawal_dr` (`NUMERIC(14,2)`, nullable), `deposit_cr` (`NUMERIC(14,2)`, nullable), `balance` (`NUMERIC(14,2)`), `is_opening_balance` (`BOOLEAN`), `line_sequence` (`INTEGER`, nullable), `created_at`, `updated_at`.
- **Constraints & Indexes**: `CHECK(NOT (withdrawal_dr IS NOT NULL AND deposit_cr IS NOT NULL))`, partial unique index `UQ(tenant_id, bank_account_id, ref_no) WHERE ref_no IS NOT NULL`, `IX(tenant_id, bank_account_id, txn_date)`, partial index `IX(tenant_id, ref_no) WHERE ref_no IS NOT NULL`.

---

## 5. Key Design Decisions & Reconciliation Findings

### 5.1 Central Kitchen (`CK`) Consolidation
- `outlets` contains **one** `CK` record (`outlet_code = 'CK'`, `outlet_name = 'Central Kitchen'`, `format = 'Central kitchen + staff canteen'`).
- In `purchase_invoices`, both `"Central Kitchen - Bommasandra"` (31 invoices) and `"Staff Canteen (CK)"` (12 invoices) resolve their `outlet_id` to `CK` while preserving the original string in `bill_to_label`.

### 5.2 Investigation of `Vendor payables` vs. `Purchase invoices` & `Bank statement`
Direct inspection of `data/processed/restaurant_cleaned_v2.xlsx` revealed why `Vendor payables` (`50` rows, `as_of_date = 2026-11-30`) has **zero numerical difference** against `Purchase invoices` (`150` rows), and what payment information is (and is not) present:

1. **Why the reconciliation difference is zero**: `Vendor payables` is a sheet-level summary computed directly from `Purchase invoices` as of `2026-11-30` (`no_of_bills = 3` per active vendor, `invoiced = SUM(invoice_total)`, `paid = SUM(amount_paid)`, `outstanding = SUM(balance_due)`, and all aging buckets match `2026-11-30 - due_date` with `0.0000` max error).
2. **How payments and adjustments are represented**:
   - The workbook contains **no dedicated vendor payment ledger, credit note, or adjustment table**.
   - Payment state on `Purchase invoices` is represented only by summary columns (`amount_paid`, `balance_due`, `payment_status`, and a single optional `payment_ref`). Payment dates, payment modes, TDS deductions, and partial-payment histories are absent on `Purchase invoices`.
   - Out of `95` non-unpaid invoices (`82 Paid` + `13 Part paid`), **`10` invoices (`7 Paid`, `3 Part paid`) have `payment_ref = NULL`**.
   - Cross-checking `Purchase invoices.payment_ref` against `Bank statement.ref_no` finds all `84` distinct non-null `payment_ref` values in `Bank statement` (`R26103002467` is shared by 2 invoices), and `4` bank disbursements (`I26103001388`, `N26101603622`, `N26110604510`, `I26112002323`) are **combined batch payments** whose `withdrawal_dr` equals the sum of a referenced invoice plus one of the `payment_ref = NULL` paid invoices (`INV-2522`, `659`, `INV-3250`, `BC0102`, respectively).
   - The remaining `6` `payment_ref = NULL` paid/part-paid invoices (`SK0002`, `GV/26-27/176`, `SP0013`, `GV0021`, `AB/26-27/309`, `INV-2470`) have no linked bank reference in the sheet.
3. **Design consequence**:
   - `vendor_payable_snapshots` preserves the imported November 30, 2026 snapshot independently of `purchase_invoices` without assuming `invoiced == outstanding`.
   - Missing payment records/dates are **never fabricated**; `purchase_invoices.payment_ref` remains nullable and non-unique to reflect real batch payments and unreferenced settlements.

### 5.3 Revenue Non-Double-Counting Across `payment_channels`, `aggregator_payouts`, and `bank_statement_transactions`
- **POS & Catering Revenue**: Recognized in `daily_sales` (which includes `Dine-in`, `Takeaway`, `Swiggy`, `Zomato`, and `Catering` — note `daily_sales` Catering `total_billed` sums to `2,904,119.40`, matching `catering_invoices.invoice_total` `2,904,119.40` across all 34 events).
- **Cash/UPI/Card & Aggregator Settlements**: Next-day `UPI SETTLEMENT MID ...`, `MERCHANT SETTL ...` (card), `CASH DEP ...`, `NEFT CR-SWIGGY/ZOMATO`, and catering receipts in `bank_statement_transactions` are **cash settlements of already-recorded sales**, not incremental revenue. Separating `payment_channels` (`is_settlement_source = true`) from `bank_accounts` and `daily_sales` keeps revenue recognition strictly separate from bank cash-flow ledger lines.

---

## 6. Assumptions & Unresolved Ambiguities

1. **Vendor Name Spelling Variations**: `Purchase invoices.vendor_name_as_on_bill` has 89 distinct spellings across 50 `vendor_id`s (e.g., `"Shree Balaji"` vs. master vendor name); `vendor_id` is canonical, while `vendor_name_as_on_bill` is preserved verbatim.
2. **Unreferenced Paid/Part-Paid Purchase Invoices**: 6 paid/part-paid purchase invoices have `payment_ref = NULL` without an obvious batch match in `Bank statement` (`SK0002`, `GV/26-27/176`, `SP0013`, `GV0021`, `AB/26-27/309`, `INV-2470`). Whether these were settled via cash/other modes or omitted references cannot be inferred from the workbook alone.
3. **Future Multi-Bank / Multi-Outlet Cash Granularity**: `cash_handling_accounts.outlet_id` is nullable so a tenant can either record a single tenant-wide `"Outlet cash"` account (`Each outlet`) or one row per physical outlet counter.
4. **Catering Partial Payments**: `Catering invoices` has 3 `Part paid` invoices (`NO/CAT/260105`, `NO/CAT/260109`, `NO/CAT/260111`) with a single `received_on` date and `amount_received`. Multiple partial installments per invoice would require a child `catering_receipts` table in a later phase if partial payment history is needed.
