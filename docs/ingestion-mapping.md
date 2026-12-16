# RestroMind AI — Worksheet-to-Database Ingestion Mapping

This document specifies the complete mapping from `data/processed/restaurant_cleaned_v2.xlsx` (and compatible raw workbook `data/raw/Copy of Restaurant chain dummy data Sep-Nov 2026.xlsx`) into PostgreSQL (`restromind_dev`).

---

## 1. Worksheet Inventory & Roles

| # | Source Worksheet | Cleaned Rows | Raw Rows | Role | Destination Table(s) |
| --- | --- | ---: | ---: | --- | --- |
| 1 | `Readme` | 17 | 18 | Documentation only | *(Not persisted as business rows)* |
| 2 | `Summary` | 43 | 43 | Reconciliation control source | *(Parsed in-memory for 34 reconciliation checks)* |
| 3 | `Data_Quality_Report` | 11 | *(N/A)* | Audit metadata | Summarized in `ingestion_batches.notes` |
| 4 | `Cleaning_Log` | 32 | *(N/A)* | Audit metadata | Summarized in `ingestion_batches.notes` |
| 5 | `Outlets` | 9 | 9 | Imported (Master) | `outlets` |
| 6 | `Vendors` | 100 | 100 | Imported (Master) | `vendors` |
| 7 | `Bank accounts` | 4 | 4 | Imported (Treasury split) | `bank_accounts`, `payment_channels`, `cash_handling_accounts` |
| 8 | `Daily sales` | 2,946 | 2,946 | Imported (Fact) | `daily_sales` |
| 9 | `Catering invoices` | 34 | 34 | Imported (Fact) | `catering_invoices` |
| 10 | `Aggregator payouts` | 208 | 208 | Imported (Fact) | `aggregator_payouts` |
| 11 | `Purchase invoices` | 150 | 150 | Imported (Fact) | `purchase_invoices` |
| 12 | `Vendor payables` | 50 | 51 *(incl. Total)* | Imported (Snapshot) | `vendor_payable_snapshots` |
| 13 | `Petty cash` | 218 | 218 | Imported (Fact) | `petty_cash_expenses` |
| 14 | `Cash-UPI variance` | 159 | 159 | Imported (Fact) | `cash_upi_variances` |
| 15 | `Bank statement` | 2,087 | 2,087 | Imported (Ledger) | `bank_statement_transactions` |

Total operational rows in `restaurant_cleaned_v2.xlsx`: **5,965**.

---

## 2. Column-Level Mapping & Transformation Rules

### 2.1 `Outlets` → `outlets` (9 rows)
| Source Column | Destination Column | Conversion / Type | Null Handling | Rules & Notes |
| --- | --- | --- | --- | --- |
| `outlet_code` | `outlet_code` | `VARCHAR(30)` | Required | `CK` sets `is_central_kitchen = true` |
| `outlet` | `outlet_name` | `VARCHAR(120)` | Required | Canonical outlet name |
| `address` | `address` | `TEXT` | Required | Trimmed text |
| `format` | `format` | `VARCHAR(80)` | Required | Preserved verbatim |
| `seats` | `seats` | `INTEGER` | Optional (`NULL` for `CK`) | `seats >= 0` when non-null |
| `swiggy_restaurant_id` | `swiggy_restaurant_id` | `VARCHAR(50)` | Optional (`NULL` for `CK`) | Normalized ID text (strips `.0`) |
| `zomato_restaurant_id` | `zomato_restaurant_id` | `VARCHAR(50)` | Optional (`NULL` for `CK`) | Normalized ID text |
| `upi_mid` | `upi_mid` | `VARCHAR(50)` | Optional (`NULL` for `CK`) | Text identifier |
| `card_mid` | `card_mid` | `VARCHAR(50)` | Optional (`NULL` for `CK`) | Normalized ID text |
| `outlet_manager` | `outlet_manager` | `VARCHAR(120)` | Required | Trimmed text |
| `cashiers` | `cashiers` | `TEXT` | Optional (`NULL` for `CK`) | Comma-separated cashier names |
| `pos` | `pos_system` | `VARCHAR(60)` | Optional (`NULL` for `CK`) | E.g., `Petpooja` |

### 2.2 `Vendors` → `vendors` (100 rows)
| Source Column | Destination Column | Conversion / Type | Null Handling | Rules & Notes |
| --- | --- | --- | --- | --- |
| `vendor_id` | `vendor_code` | `VARCHAR(30)` | Required | Canonical vendor key (`V001`–`V100`) |
| `vendor_name` | `vendor_name` | `VARCHAR(255)` | Required | Master legal/trade name |
| `category` | `category` | `VARCHAR(100)` | Required | Trimmed text |
| `status` | `status` | `VARCHAR(30)` | Required | `Active` / `Inactive` |
| `gstin` | `gstin` | `VARCHAR(20)` | Optional (`9` nulls) | Preserved as `NULL` when blank |
| `area` | `area` | `VARCHAR(120)` | Required | Bengaluru locality |
| `credit_days` | `credit_days` | `INTEGER` | Required | `>= 0` |
| `contact_person` | `contact_person` | `VARCHAR(120)` | Required | Trimmed text |
| `phone` | `phone` | `VARCHAR(30)` | Required | Masked phone string preserved |
| `bank` | `bank_name` | `VARCHAR(120)` | Required | Vendor bank name |
| `account_no` | `account_number_masked` | `VARCHAR(50)` | Required | Masked account preserved |
| `onboarded_on` | `onboarded_on` | `DATE` | Optional (`15` nulls) | Explicit date parse |

### 2.3 `Bank accounts` → `bank_accounts`, `payment_channels`, `cash_handling_accounts` (4 rows)
- **Row with `type = 'Current account'`** (`Main operating account`, HDFC) → `bank_accounts` (`account_name`, `bank_name`, `branch`, `account_number_masked`, `ifsc_code`, `account_type`, `used_for`, `opening_balance`, `opening_balance_date = 2026-09-01`).
- **Rows with `type IN ('Payment gateway', 'Card acquiring')`** (`UPI / QR collections`, `Card machines`) → `payment_channels` (`channel_name`, `provider_name`, `channel_type`, `settlement_cycle_notes`, `settlement_bank_account_id → Main operating account`, `is_settlement_source = true`).
- **Row with `type = 'Cash in hand'`** (`Outlet cash`) → `cash_handling_accounts` (`account_name`, `custodian_type = bank`, `location_scope = branch`, `account_type`, `used_for`, `opening_balance`, `outlet_id = NULL`).

### 2.4 `Daily sales` → `daily_sales` (2,946 rows)
- `outlet_code` + `outlet` → resolved to `outlets.id` (`outlet_id`); raw labels validated for consistency (not duplicated into extra columns because `outlets` holds canonical code/name).
- `date` → `sale_date` (`DATE`), `day` → `day_of_week`, `month` → `sales_month`, `channel` → `channel`, `orders` → `orders_count` (`INTEGER >= 0`).
- All 13 monetary columns (`gross_sales`, `discounts`, `loyalty_redeemed`, `net_sales`, `gst_at_5_percent`, `total_billed`, `cash`, `upi`, `card`, `collected_by_aggregator_on_credit`, `aggregator_commission`, `gst_on_commission`, `penalties`) → `NUMERIC(14, 2)`.

### 2.5 `Catering invoices` → `catering_invoices` (34 rows)
- `billed_by_outlet` → normalized and resolved to `outlet_id`; original string preserved in `billed_by_outlet_label`.
- `invoice_no` (`VARCHAR(60)`), `invoice_date` / `event_date` / `due_date` (`DATE`), `received_on` (`DATE`, optional — `16` nulls), `pax` (`INTEGER > 0`), `rate_per_plate` (`NUMERIC(12,2)`), `gross`, `discount`, `net`, `gst_at_5_percent`, `invoice_total`, `amount_received`, `balance` (`NUMERIC(14,2)`), `credit_days` (`INTEGER >= 0`), `status`.

### 2.6 `Aggregator payouts` → `aggregator_payouts` (208 rows)
- `(aggregator, restaurant_id)` → resolved via `outlets.swiggy_restaurant_id` or `outlets.zomato_restaurant_id` (`outlet_id`); original `restaurant_id` stored as `VARCHAR(50)`.
- Dates (`period_from`, `period_to`, `payout_date`), `orders` → `orders_count`, monetary columns (`NUMERIC(14,2)`), nullable `amount_received`, `utr`, `difference` (`18` nulls for pending/not received), nullable `remarks` (`199` nulls).

### 2.7 `Purchase invoices` → `purchase_invoices` (150 rows)
- `vendor_id` → resolved to `vendors.id` via `vendor_code` (never fuzzy-matched); `vendor_name_as_on_bill` and `vendor_gstin` preserved verbatim.
- `bill_to` → resolved to `outlets.id`; **both `"Central Kitchen - Bommasandra"` (31 rows) and `"Staff Canteen (CK)"` (12 rows) link to the single `CK` outlet** while preserving the exact `bill_to` string in `bill_to_label`.
- `gst_rate` → `NUMERIC(6,4)`; `taxable_value`, `cgst`, `sgst`, `igst`, `invoice_total`, `amount_paid`, `balance_due` → `NUMERIC(14,2)`. `payment_ref` nullable (`65` nulls; `10` flagged for review on `Paid`/`Part paid` bills).

### 2.8 `Vendor payables` → `vendor_payable_snapshots` (50 rows)
- `vendor_id` → resolved to `vendors.id`; linked to `ingestion_batches.id` (`ingestion_batch_id`), `source_sheet = 'Vendor payables'`, `source_file`.
- Preserves `as_of_date` (`2026-11-30`), `vendor_name_snapshot`, `category_snapshot`, `credit_days_snapshot`, `no_of_bills`, `invoiced_amount`, `paid_amount`, `outstanding_amount`, and all 5 aging buckets (`overdue_90_days` → `overdue_90_plus_days`).
- Raw workbook header banners (`As of 30 Nov 2026`) and the presentation `Total` row are separated during workbook reading so only the 50 vendor records are imported.

### 2.9 `Petty cash` → `petty_cash_expenses` (218 rows)
- `outlet_code` / `outlet` → resolved to `outlet_id` (raw `outlet` name preserved in `outlet_name_label`), `cash_account_id` → linked to `Outlet cash` in `cash_handling_accounts`.
- `bill_available` (`Yes`/`No`) → `BOOLEAN`; `paid_to` nullable (`11` nulls).

### 2.10 `Cash-UPI variance` → `cash_upi_variances` (159 rows)
- `outlet` → normalized via `OUTLET_NAME_ALIASES` (`Indira Nagar` → `Indiranagar`, `Kormangala` → `Koramangala`, `Malleswaram` → `Malleshwaram`) and resolved to `outlet_id` (raw label preserved in `outlet_name_label`).
- Linked optionally to `cash_handling_accounts` (`Outlet cash`) and `payment_channels` (`UPI / QR collections`).
- `cashier_remarks` nullable (`34` nulls).

### 2.11 `Bank statement` → `bank_statement_transactions` (2,087 rows)
- Linked strictly to `Main operating account` in `bank_accounts` (`bank_account_id`).
- `narration` preserved verbatim (`TEXT`); `ref_no` nullable (`1` null on `OPENING BALANCE`), `withdrawal_dr` (`1,937` nulls), `deposit_cr` (`151` nulls), `balance` (`NUMERIC(14,2)`), `is_opening_balance = true` when `narration == 'OPENING BALANCE'`, `line_sequence` (`1`–`2087`).

---

## 3. Unmapped / Non-Business Columns & Preservation
- `Daily sales.outlet_code` & `outlet`: Validated against `outlets` and represented via `daily_sales.outlet_id` (no redundant denormalized copy needed since `Daily sales` uses canonical names).
- `Petty cash.outlet_code`: Resolved via `outlets` to `petty_cash_expenses.outlet_id`; `outlet` label preserved in `outlet_name_label`.
- `Readme`, `Data_Quality_Report`, `Cleaning_Log`: Summarized in `ingestion_batches.notes` JSON metadata rather than business tables.
- `Summary`: Parsed in `reconciler.py` as the authoritative control benchmark.
