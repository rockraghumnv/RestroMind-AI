# RestroMind AI — Ingestion Validation, Normalization & Reconciliation Rules

## 1. Missing Value Rules
- **`NULL` vs. Empty String vs. Zero**:
  - Whitespace-only strings, `None`, and `NaN` normalize to `NULL` (`None`).
  - Numeric `0` / `0.00` is preserved as `Decimal("0.00")` and **never** collapsed into `NULL`.
  - Missing monetary values (`NULL`) are **never** silently converted to `0` (e.g., pending `aggregator_payouts.amount_received`, `difference`, and one-sided `bank_statement_transactions.withdrawal_dr` / `deposit_cr` remain `NULL`).
- **Required vs. Optional Fields**:
  - Missing required fields cause immediate row rejection (`rejected_rows`).
  - Optional missing fields (`Outlets` `CK` POS/MID columns, `Vendors.gstin`, `Vendors.onboarded_on`, `Catering invoices.received_on`, `Aggregator payouts` pending fields/remarks, `Purchase invoices.vendor_gstin`/`payment_ref`, `Petty cash.paid_to`, `Cash-UPI variance.cashier_remarks`, `Bank statement.ref_no`/`withdrawal_dr`/`deposit_cr`) persist cleanly as `NULL`.

## 2. Controlled Name Normalization & Reference Resolution
- **Outlet Aliases** (`OUTLET_NAME_ALIASES`): Explicit mapping for known spelling variants (`Indira Nagar` → `Indiranagar`, `Kormangala` → `Koramangala`, `Malleswaram` → `Malleshwaram`) and outlet codes (`BLR01`–`BLR08`). Unknown names are never fuzzy-guessed and are rejected as unresolved references.
- **Central Kitchen (`CK`)**: `"Central Kitchen - Bommasandra"` and `"Staff Canteen (CK)"` in `Purchase invoices.bill_to` resolve to the single `CK` outlet while preserving the original label in `bill_to_label`.
- **Vendors**: Resolved deterministically by `vendor_code` (`vendor_id`) → unique `gstin` → unambiguous exact normalized `vendor_name`. Original `vendor_name_as_on_bill` is preserved verbatim; variations from master `Vendors.vendor_name` emit a `VENDOR_BILL_NAME_VARIATION` review flag (`30` rows in the workbook).

## 3. Date Parsing Rules
- Native Excel `date`/`datetime` values are accepted directly (`8,676` date cells in `restaurant_cleaned_v2.xlsx`).
- String dates are parsed only against explicit formats (`%Y-%m-%d`, `%d-%m-%Y`, `%d/%m/%Y`, `%d-%m-%y`, `%d/%m/%y`, `%d %b %Y`, `%d-%b-%Y`, `%d %B %Y`, `%d-%b-%y`).
- **Ambiguity Protection**:
  - `date_order="DMY"` applies Indian day-first parsing (verified `0` differences across all `40` mixed-format string dates in raw `Purchase invoices.Invoice date` vs. `restaurant_cleaned_v2.xlsx`).
  - `date_order="STRICT"` rejects/quarantines numeric `XX/YY/ZZZZ` strings where both `XX <= 12`, `YY <= 12`, and `XX != YY`.
- Unparseable strings are always rejected with the original raw cell preserved in the rejection payload.

## 4. Bank Narration Rules
- `narration` is preserved **verbatim**; truncated bank descriptions are never invented or reconstructed.
- Transactions are matched using `ref_no` (for vendor `payment_ref`), UTR substrings (for `aggregator_payouts`), and known operating prefixes (`MERCHANT SETTL`, `UPI SETTLEMENT`, `CASH DEP`, `NEFT CR-`, `BULK SALARY`, `SI-RENT-`, `BILLPAY-BESCOM-`, `GST `).
- Unmatched transactions emit `UNMATCHED_BANK_TXN` review flags (`9` rows in the workbook, surfacing e.g. `N26091102164` for invoice `SK0002`) without rejecting valid bank ledger rows.

## 5. Row-Level Arithmetic & Duplicate Rules
- Financial formulas are checked within `₹0.05` rounding tolerance without mutating source values:
  - `Daily sales`: `gross - discounts - loyalty == net`, `net + gst == total_billed`, `cash + upi + card + agg_credit == total_billed`.
  - `Catering invoices`: `pax * rate_per_plate == gross`, `gross - discount == net`, `net + gst == invoice_total`, `invoice_total - amount_received == balance`.
  - `Aggregator payouts`: `net_order_value - commission - gst_on_commission - penalties - ads - tds == payout_expected`.
  - `Purchase invoices`: `taxable + cgst + sgst + igst == invoice_total`, `invoice_total - amount_paid == balance_due`.
  - `Vendor payables`: `invoiced - paid == outstanding` and sum of aging buckets `== outstanding`.
  - `Cash-UPI variance`: `cash_difference + upi_difference == net_difference`.
  - `Bank statement`: `prev_balance + deposit_cr - withdrawal_dr == balance`; never both `withdrawal_dr` and `deposit_cr` non-null.
- Within-sheet business-key duplicates are rejected; legitimate repeated references across different bills (`Purchase invoices.payment_ref` batch payments) are allowed.
