# RestroMind AI — Business Glossary & Financial Rules

This glossary defines canonical restaurant finance terms stored in `backend/app/analytics_engine/context/business_glossary.py`.

---

## 1. Global Financial & Accounting Rules

1. **No Revenue Double-Counting**: Never add bank settlement credits (`bank_statement_transactions.deposit_cr`) to POS `daily_sales.net_sales` as new revenue.
2. **Strict Settlement Status**: Never classify `Short received`, `Not received`, or `Pending - not yet due` aggregator payouts as received cash.
3. **No Reference Fabrication**: Never invent missing `payment_ref` or UTR values (`10` paid/part-paid purchase invoices legitimately have `NULL` `payment_ref`).
4. **Invoice vs. Payment vs. Balance**: Always keep `purchase_invoices.invoice_total`, `amount_paid`, and `balance_due` distinct.
5. **Snapshot Isolation**: Never treat `vendor_payable_snapshots` as individual purchase bills, and never sum `outstanding_amount` across different `as_of_date` snapshots.
6. **No False Net Profit**: Never present `(net_sales - purchase_invoices)` as net profit; purchase invoices exclude payroll, rent, power, GST remittances, and petty cash.
7. **NULL vs. Zero**: Never assume `NULL` monetary fields mean `0.00` (e.g., pending `aggregator_payouts.amount_received`, one-sided bank `withdrawal_dr`/`deposit_cr`).
8. **Source Fidelity**: Preserve original `bill_to_label`, `vendor_name_as_on_bill`, and truncated bank `narration` verbatim.

---

## 2. Canonical Glossary Terms (20 Curated Entries)

| Term | Type | Primary Table(s) | Calculation / Key Guidance |
| --- | --- | --- | --- |
| **Gross sales** | `transaction_flow` | `daily_sales` | `SUM(gross_sales)` before discounts, loyalty redemptions, and 5% GST. |
| **Net sales** | `transaction_flow` | `daily_sales`, `outlets` | `SUM(net_sales)` (`gross_sales - discounts - loyalty_redeemed`); canonical revenue figure. |
| **Discounts** | `transaction_flow` | `daily_sales` | `SUM(discounts)`; stored separately from `loyalty_redeemed`. |
| **Purchase invoice amount** | `transaction_flow` | `purchase_invoices`, `vendors`, `outlets` | `SUM(invoice_total)` (GST-inclusive) or `SUM(taxable_value)`; use `bill_to_label` to split CK vs Staff Canteen. |
| **Amount paid** | `transaction_flow` | `purchase_invoices`, `catering_invoices`, `vendor_payable_snapshots` | `SUM(amount_paid)`; remember 4 bank debits pay multiple bills in batches. |
| **Balance due** | `transaction_flow` | `purchase_invoices`, `vendors` | `SUM(balance_due)` (`invoice_total - amount_paid`) at individual bill level. |
| **Vendor outstanding** | `point_in_time_snapshot` | `vendor_payable_snapshots`, `vendors`, `ingestion_batches` | Filter to a single `as_of_date` before `SUM(outstanding_amount)` or aging buckets. |
| **Catering receivables** | `transaction_flow` | `catering_invoices`, `outlets` | `SUM(balance)` for unpaid/part-paid B2B event invoices (do not add `invoice_total` to `daily_sales`). |
| **Aggregator payouts** | `reconciliation_metric` | `aggregator_payouts`, `outlets` | `SUM(payout_expected)` vs `SUM(amount_received) WHERE amount_received IS NOT NULL`. |
| **Aggregator short receipts** | `reconciliation_metric` | `aggregator_payouts`, `outlets` | `SUM(ABS(difference)) WHERE status = 'Short received'`. |
| **Bank inflows** | `transaction_flow` | `bank_statement_transactions`, `bank_accounts` | `SUM(deposit_cr) WHERE is_opening_balance IS FALSE AND deposit_cr IS NOT NULL`. |
| **Bank outflows** | `transaction_flow` | `bank_statement_transactions`, `bank_accounts` | `SUM(withdrawal_dr) WHERE is_opening_balance IS FALSE AND withdrawal_dr IS NOT NULL`. |
| **Bank closing balance** | `point_in_time_snapshot` | `bank_statement_transactions`, `bank_accounts` | Latest `balance` ordered by `txn_date DESC, line_sequence DESC` (never `SUM(balance)`). |
| **Cash-UPI variance** | `reconciliation_metric` | `cash_upi_variances`, `outlets`, `payment_channels`, `cash_handling_accounts` | `SUM(cash_difference)`, `SUM(upi_difference)`, `SUM(net_difference)`. |
| **Outlet** | `master_entity` | `outlets` | Join on `(tenant_id, outlet_id)`; `CK` covers Central Kitchen + Staff Canteen. |
| **Payment channel** | `master_entity` | `payment_channels`, `bank_accounts` | UPI/QR & Card POS rails (`is_settlement_source = true`); separate from `bank_accounts`. |
| **Cash-handling account** | `master_entity` | `cash_handling_accounts`, `petty_cash_expenses`, `cash_upi_variances`, `outlets` | Counter cash-in-hand (`Outlet cash`), separate from `bank_accounts`. |
| **Ingestion batch** | `provenance_entity` | `ingestion_batches`, `vendor_payable_snapshots` | Workbook upload provenance; filter `status = 'completed'`. |
| **Tenant** | `master_entity` | `tenants` | Platform organization entity; tenant identity injected strictly by server context. |
| **Petty cash expense** | `transaction_flow` | `petty_cash_expenses`, `outlets`, `cash_handling_accounts` | `SUM(amount)` for counter cash vouchers paid by cashiers. |
