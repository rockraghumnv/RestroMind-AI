-- RestroMind AI — Phase 1 Verified Multi-Table Analytical Queries
-- All queries require :tenant_id (UUID) binding and aggregate one-to-many fact
-- tables independently in CTEs before joining to prevent Cartesian fan-out.
-- Bank settlements and aggregator payouts are reported separately from POS
-- sales revenue to prevent double-counting.

-- ============================================================================
-- 1. Tenant -> Outlets -> Daily Sales
-- ============================================================================
-- name: q1_tenant_outlet_daily_sales
SELECT
    t.tenant_code,
    o.outlet_code,
    o.outlet_name,
    ds.channel,
    COUNT(ds.id) AS day_rows,
    COALESCE(SUM(ds.orders_count), 0) AS total_orders,
    COALESCE(SUM(ds.net_sales), 0)::NUMERIC(14, 2) AS total_net_sales,
    COALESCE(SUM(ds.gst_at_5_percent), 0)::NUMERIC(14, 2) AS total_gst,
    COALESCE(SUM(ds.total_billed), 0)::NUMERIC(14, 2) AS total_billed
FROM tenants t
JOIN outlets o
    ON o.tenant_id = t.id
LEFT JOIN daily_sales ds
    ON ds.tenant_id = o.tenant_id
   AND ds.outlet_id = o.id
WHERE t.id = :tenant_id
GROUP BY t.tenant_code, o.outlet_code, o.outlet_name, ds.channel
ORDER BY o.outlet_code, ds.channel;

-- ============================================================================
-- 2. Tenant -> Outlets -> Purchase Invoices -> Vendors
-- ============================================================================
-- name: q2_tenant_outlet_purchase_vendors
SELECT
    t.tenant_code,
    o.outlet_code,
    o.outlet_name,
    pi.bill_to_label,
    v.vendor_code,
    v.vendor_name,
    COUNT(pi.id) AS invoice_count,
    COALESCE(SUM(pi.invoice_total), 0)::NUMERIC(14, 2) AS total_invoiced,
    COALESCE(SUM(pi.amount_paid), 0)::NUMERIC(14, 2) AS total_paid,
    COALESCE(SUM(pi.balance_due), 0)::NUMERIC(14, 2) AS total_balance_due
FROM tenants t
JOIN outlets o
    ON o.tenant_id = t.id
JOIN purchase_invoices pi
    ON pi.tenant_id = o.tenant_id
   AND pi.outlet_id = o.id
JOIN vendors v
    ON v.tenant_id = pi.tenant_id
   AND v.id = pi.vendor_id
WHERE t.id = :tenant_id
GROUP BY t.tenant_code, o.outlet_code, o.outlet_name, pi.bill_to_label, v.vendor_code, v.vendor_name
ORDER BY o.outlet_code, pi.bill_to_label, v.vendor_code;

-- ============================================================================
-- 3. Tenant -> Vendors -> Purchase Invoices -> Vendor Payable Snapshots
--    (Aggregates purchase_invoices per vendor BEFORE joining snapshots)
-- ============================================================================
-- name: q3_tenant_vendor_invoices_vs_snapshots
WITH invoice_rollup AS (
    SELECT
        pi.tenant_id,
        pi.vendor_id,
        COUNT(*) AS invoice_count,
        COALESCE(SUM(pi.invoice_total), 0)::NUMERIC(14, 2) AS live_invoiced,
        COALESCE(SUM(pi.amount_paid), 0)::NUMERIC(14, 2) AS live_paid,
        COALESCE(SUM(pi.balance_due), 0)::NUMERIC(14, 2) AS live_outstanding
    FROM purchase_invoices pi
    WHERE pi.tenant_id = :tenant_id
    GROUP BY pi.tenant_id, pi.vendor_id
)
SELECT
    t.tenant_code,
    v.vendor_code,
    v.vendor_name,
    COALESCE(ir.invoice_count, 0) AS live_invoice_count,
    COALESCE(ir.live_invoiced, 0)::NUMERIC(14, 2) AS live_invoiced,
    COALESCE(ir.live_paid, 0)::NUMERIC(14, 2) AS live_paid,
    COALESCE(ir.live_outstanding, 0)::NUMERIC(14, 2) AS live_outstanding,
    vps.as_of_date,
    vps.outstanding_amount AS snapshot_outstanding,
    (COALESCE(ir.live_outstanding, 0) - COALESCE(vps.outstanding_amount, 0))::NUMERIC(14, 2) AS reconciliation_diff,
    ib.source_name AS snapshot_source_batch
FROM tenants t
JOIN vendors v
    ON v.tenant_id = t.id
LEFT JOIN invoice_rollup ir
    ON ir.tenant_id = v.tenant_id
   AND ir.vendor_id = v.id
LEFT JOIN vendor_payable_snapshots vps
    ON vps.tenant_id = v.tenant_id
   AND vps.vendor_id = v.id
LEFT JOIN ingestion_batches ib
    ON ib.tenant_id = vps.tenant_id
   AND ib.id = vps.ingestion_batch_id
WHERE t.id = :tenant_id
ORDER BY v.vendor_code, vps.as_of_date;

-- ============================================================================
-- 4. Tenant -> Outlets -> Petty Cash Expenses
-- ============================================================================
-- name: q4_tenant_outlet_petty_cash
SELECT
    t.tenant_code,
    o.outlet_code,
    o.outlet_name,
    cha.account_name AS cash_account_name,
    COUNT(pce.id) AS expense_count,
    COALESCE(SUM(pce.amount), 0)::NUMERIC(14, 2) AS total_petty_cash,
    COUNT(*) FILTER (WHERE pce.bill_available IS TRUE) AS with_bill_count
FROM tenants t
JOIN outlets o
    ON o.tenant_id = t.id
LEFT JOIN petty_cash_expenses pce
    ON pce.tenant_id = o.tenant_id
   AND pce.outlet_id = o.id
LEFT JOIN cash_handling_accounts cha
    ON cha.tenant_id = pce.tenant_id
   AND cha.id = pce.cash_account_id
WHERE t.id = :tenant_id
GROUP BY t.tenant_code, o.outlet_code, o.outlet_name, cha.account_name
ORDER BY o.outlet_code;

-- ============================================================================
-- 5. Tenant -> Outlets -> Cash-UPI Variances -> Payment Channels
-- ============================================================================
-- name: q5_tenant_outlet_variances_channels
SELECT
    t.tenant_code,
    o.outlet_code,
    o.outlet_name,
    pc.channel_name AS payment_channel_name,
    COUNT(cuv.id) AS variance_days,
    COALESCE(SUM(cuv.cash_difference), 0)::NUMERIC(14, 2) AS total_cash_diff,
    COALESCE(SUM(cuv.upi_difference), 0)::NUMERIC(14, 2) AS total_upi_diff,
    COALESCE(SUM(cuv.net_difference), 0)::NUMERIC(14, 2) AS total_net_diff
FROM tenants t
JOIN outlets o
    ON o.tenant_id = t.id
JOIN cash_upi_variances cuv
    ON cuv.tenant_id = o.tenant_id
   AND cuv.outlet_id = o.id
LEFT JOIN payment_channels pc
    ON pc.tenant_id = cuv.tenant_id
   AND pc.id = cuv.payment_channel_id
WHERE t.id = :tenant_id
GROUP BY t.tenant_code, o.outlet_code, o.outlet_name, pc.channel_name
ORDER BY o.outlet_code;

-- ============================================================================
-- 6. Tenant -> Bank Accounts -> Bank Statement Transactions
-- ============================================================================
-- name: q6_tenant_bank_account_statements
SELECT
    t.tenant_code,
    ba.account_name,
    ba.bank_name,
    ba.opening_balance AS master_opening_balance,
    COUNT(bst.id) FILTER (WHERE bst.is_opening_balance IS FALSE) AS operating_txn_count,
    COALESCE(SUM(bst.deposit_cr) FILTER (WHERE bst.is_opening_balance IS FALSE), 0)::NUMERIC(14, 2) AS total_deposits_cr,
    COALESCE(SUM(bst.withdrawal_dr) FILTER (WHERE bst.is_opening_balance IS FALSE), 0)::NUMERIC(14, 2) AS total_withdrawals_dr,
    MAX(bst.balance) FILTER (WHERE bst.is_opening_balance IS TRUE) AS statement_opening_balance
FROM tenants t
JOIN bank_accounts ba
    ON ba.tenant_id = t.id
LEFT JOIN bank_statement_transactions bst
    ON bst.tenant_id = ba.tenant_id
   AND bst.bank_account_id = ba.id
WHERE t.id = :tenant_id
GROUP BY t.tenant_code, ba.account_name, ba.bank_name, ba.opening_balance
ORDER BY ba.account_name;

-- ============================================================================
-- 7. Tenant -> Outlets -> Daily Sales + Catering Invoices + Aggregator Payouts
--    (Independent CTE aggregations; POS, B2B catering receivables, and
--     aggregator cash payouts are reported as distinct columns, never summed)
-- ============================================================================
-- name: q7_tenant_outlet_sales_catering_payouts
WITH pos_sales AS (
    SELECT
        ds.tenant_id,
        ds.outlet_id,
        COALESCE(SUM(ds.net_sales), 0)::NUMERIC(14, 2) AS pos_net_sales,
        COALESCE(SUM(ds.total_billed), 0)::NUMERIC(14, 2) AS pos_total_billed
    FROM daily_sales ds
    WHERE ds.tenant_id = :tenant_id
    GROUP BY ds.tenant_id, ds.outlet_id
),
catering_ar AS (
    SELECT
        ci.tenant_id,
        ci.outlet_id,
        COUNT(*) AS catering_invoice_count,
        COALESCE(SUM(ci.invoice_total), 0)::NUMERIC(14, 2) AS catering_invoiced,
        COALESCE(SUM(ci.amount_received), 0)::NUMERIC(14, 2) AS catering_received,
        COALESCE(SUM(ci.balance), 0)::NUMERIC(14, 2) AS catering_receivable_balance
    FROM catering_invoices ci
    WHERE ci.tenant_id = :tenant_id
    GROUP BY ci.tenant_id, ci.outlet_id
),
agg_settlements AS (
    SELECT
        ap.tenant_id,
        ap.outlet_id,
        COUNT(*) AS payout_statement_count,
        COALESCE(SUM(ap.payout_expected), 0)::NUMERIC(14, 2) AS aggregator_payout_expected,
        COALESCE(SUM(ap.amount_received), 0)::NUMERIC(14, 2) AS aggregator_amount_received,
        COALESCE(SUM(ap.difference), 0)::NUMERIC(14, 2) AS aggregator_short_or_diff
    FROM aggregator_payouts ap
    WHERE ap.tenant_id = :tenant_id
    GROUP BY ap.tenant_id, ap.outlet_id
)
SELECT
    t.tenant_code,
    o.outlet_code,
    o.outlet_name,
    COALESCE(ps.pos_net_sales, 0)::NUMERIC(14, 2) AS pos_net_sales,
    COALESCE(ps.pos_total_billed, 0)::NUMERIC(14, 2) AS pos_total_billed,
    COALESCE(ca.catering_invoice_count, 0) AS catering_invoice_count,
    COALESCE(ca.catering_invoiced, 0)::NUMERIC(14, 2) AS catering_invoiced,
    COALESCE(ca.catering_received, 0)::NUMERIC(14, 2) AS catering_received,
    COALESCE(ca.catering_receivable_balance, 0)::NUMERIC(14, 2) AS catering_receivable_balance,
    COALESCE(ag.payout_statement_count, 0) AS payout_statement_count,
    COALESCE(ag.aggregator_payout_expected, 0)::NUMERIC(14, 2) AS aggregator_payout_expected,
    COALESCE(ag.aggregator_amount_received, 0)::NUMERIC(14, 2) AS aggregator_amount_received,
    COALESCE(ag.aggregator_short_or_diff, 0)::NUMERIC(14, 2) AS aggregator_short_or_diff
FROM tenants t
JOIN outlets o
    ON o.tenant_id = t.id
LEFT JOIN pos_sales ps
    ON ps.tenant_id = o.tenant_id AND ps.outlet_id = o.id
LEFT JOIN catering_ar ca
    ON ca.tenant_id = o.tenant_id AND ca.outlet_id = o.id
LEFT JOIN agg_settlements ag
    ON ag.tenant_id = o.tenant_id AND ag.outlet_id = o.id
WHERE t.id = :tenant_id
ORDER BY o.outlet_code;

-- ============================================================================
-- 8. Comprehensive Fan-Out-Safe Outlet Financial Report
--    (Pre-aggregates every outlet-scoped fact table independently before
--     joining to tenants + outlets)
-- ============================================================================
-- name: q8_comprehensive_outlet_financial_report
WITH sales_agg AS (
    SELECT
        ds.tenant_id,
        ds.outlet_id,
        COUNT(*) AS sales_rows,
        COALESCE(SUM(ds.net_sales), 0)::NUMERIC(14, 2) AS net_sales,
        COALESCE(SUM(ds.total_billed), 0)::NUMERIC(14, 2) AS total_billed
    FROM daily_sales ds
    WHERE ds.tenant_id = :tenant_id
    GROUP BY ds.tenant_id, ds.outlet_id
),
catering_agg AS (
    SELECT
        ci.tenant_id,
        ci.outlet_id,
        COALESCE(SUM(ci.invoice_total), 0)::NUMERIC(14, 2) AS catering_invoiced,
        COALESCE(SUM(ci.balance), 0)::NUMERIC(14, 2) AS catering_open_balance
    FROM catering_invoices ci
    WHERE ci.tenant_id = :tenant_id
    GROUP BY ci.tenant_id, ci.outlet_id
),
payout_agg AS (
    SELECT
        ap.tenant_id,
        ap.outlet_id,
        COALESCE(SUM(ap.payout_expected), 0)::NUMERIC(14, 2) AS aggregator_payout_expected,
        COALESCE(SUM(ap.amount_received), 0)::NUMERIC(14, 2) AS aggregator_settled_cash
    FROM aggregator_payouts ap
    WHERE ap.tenant_id = :tenant_id
    GROUP BY ap.tenant_id, ap.outlet_id
),
purchase_agg AS (
    SELECT
        pi.tenant_id,
        pi.outlet_id,
        COUNT(*) AS purchase_invoice_count,
        COALESCE(SUM(pi.invoice_total), 0)::NUMERIC(14, 2) AS purchase_invoiced,
        COALESCE(SUM(pi.amount_paid), 0)::NUMERIC(14, 2) AS purchase_paid,
        COALESCE(SUM(pi.balance_due), 0)::NUMERIC(14, 2) AS purchase_balance_due
    FROM purchase_invoices pi
    WHERE pi.tenant_id = :tenant_id
    GROUP BY pi.tenant_id, pi.outlet_id
),
petty_cash_agg AS (
    SELECT
        pce.tenant_id,
        pce.outlet_id,
        COALESCE(SUM(pce.amount), 0)::NUMERIC(14, 2) AS petty_cash_total
    FROM petty_cash_expenses pce
    WHERE pce.tenant_id = :tenant_id
    GROUP BY pce.tenant_id, pce.outlet_id
),
variance_agg AS (
    SELECT
        cuv.tenant_id,
        cuv.outlet_id,
        COALESCE(SUM(cuv.cash_difference), 0)::NUMERIC(14, 2) AS cash_variance_total,
        COALESCE(SUM(cuv.upi_difference), 0)::NUMERIC(14, 2) AS upi_variance_total,
        COALESCE(SUM(cuv.net_difference), 0)::NUMERIC(14, 2) AS net_variance_total
    FROM cash_upi_variances cuv
    WHERE cuv.tenant_id = :tenant_id
    GROUP BY cuv.tenant_id, cuv.outlet_id
)
SELECT
    t.tenant_code,
    o.outlet_code,
    o.outlet_name,
    o.is_central_kitchen,
    COALESCE(sa.net_sales, 0)::NUMERIC(14, 2) AS pos_net_sales,
    COALESCE(sa.total_billed, 0)::NUMERIC(14, 2) AS pos_total_billed,
    COALESCE(ca.catering_invoiced, 0)::NUMERIC(14, 2) AS catering_invoiced,
    COALESCE(ca.catering_open_balance, 0)::NUMERIC(14, 2) AS catering_open_balance,
    COALESCE(pa.aggregator_payout_expected, 0)::NUMERIC(14, 2) AS aggregator_payout_expected,
    COALESCE(pa.aggregator_settled_cash, 0)::NUMERIC(14, 2) AS aggregator_settled_cash,
    COALESCE(pua.purchase_invoice_count, 0) AS purchase_invoice_count,
    COALESCE(pua.purchase_invoiced, 0)::NUMERIC(14, 2) AS purchase_invoiced,
    COALESCE(pua.purchase_paid, 0)::NUMERIC(14, 2) AS purchase_paid,
    COALESCE(pua.purchase_balance_due, 0)::NUMERIC(14, 2) AS purchase_balance_due,
    COALESCE(pca.petty_cash_total, 0)::NUMERIC(14, 2) AS petty_cash_total,
    COALESCE(va.cash_variance_total, 0)::NUMERIC(14, 2) AS cash_variance_total,
    COALESCE(va.upi_variance_total, 0)::NUMERIC(14, 2) AS upi_variance_total,
    COALESCE(va.net_variance_total, 0)::NUMERIC(14, 2) AS net_variance_total
FROM tenants t
JOIN outlets o
    ON o.tenant_id = t.id
LEFT JOIN sales_agg sa
    ON sa.tenant_id = o.tenant_id AND sa.outlet_id = o.id
LEFT JOIN catering_agg ca
    ON ca.tenant_id = o.tenant_id AND ca.outlet_id = o.id
LEFT JOIN payout_agg pa
    ON pa.tenant_id = o.tenant_id AND pa.outlet_id = o.id
LEFT JOIN purchase_agg pua
    ON pua.tenant_id = o.tenant_id AND pua.outlet_id = o.id
LEFT JOIN petty_cash_agg pca
    ON pca.tenant_id = o.tenant_id AND pca.outlet_id = o.id
LEFT JOIN variance_agg va
    ON va.tenant_id = o.tenant_id AND va.outlet_id = o.id
WHERE t.id = :tenant_id
ORDER BY o.outlet_code;

-- ============================================================================
-- 9. Tenant-Level Treasury & Bank Reconciliation Summary (Separate from Sales)
-- ============================================================================
-- name: q9_tenant_treasury_bank_summary
WITH bank_ledger AS (
    SELECT
        bst.tenant_id,
        COUNT(*) FILTER (WHERE bst.is_opening_balance IS FALSE) AS bank_txn_count,
        COALESCE(SUM(bst.deposit_cr) FILTER (WHERE bst.is_opening_balance IS FALSE), 0)::NUMERIC(14, 2) AS bank_inflows_cr,
        COALESCE(SUM(bst.withdrawal_dr) FILTER (WHERE bst.is_opening_balance IS FALSE), 0)::NUMERIC(14, 2) AS bank_outflows_dr
    FROM bank_statement_transactions bst
    WHERE bst.tenant_id = :tenant_id
    GROUP BY bst.tenant_id
),
channel_summary AS (
    SELECT
        pc.tenant_id,
        COUNT(*) AS payment_channel_count
    FROM payment_channels pc
    WHERE pc.tenant_id = :tenant_id
    GROUP BY pc.tenant_id
),
snapshot_summary AS (
    SELECT
        vps.tenant_id,
        MAX(vps.as_of_date) AS latest_snapshot_date,
        COALESCE(SUM(vps.outstanding_amount), 0)::NUMERIC(14, 2) AS snapshot_vendor_outstanding
    FROM vendor_payable_snapshots vps
    WHERE vps.tenant_id = :tenant_id
    GROUP BY vps.tenant_id
)
SELECT
    t.tenant_code,
    COALESCE(bl.bank_txn_count, 0) AS bank_txn_count,
    COALESCE(bl.bank_inflows_cr, 0)::NUMERIC(14, 2) AS bank_inflows_cr,
    COALESCE(bl.bank_outflows_dr, 0)::NUMERIC(14, 2) AS bank_outflows_dr,
    COALESCE(cs.payment_channel_count, 0) AS payment_channel_count,
    ss.latest_snapshot_date,
    COALESCE(ss.snapshot_vendor_outstanding, 0)::NUMERIC(14, 2) AS snapshot_vendor_outstanding
FROM tenants t
LEFT JOIN bank_ledger bl ON bl.tenant_id = t.id
LEFT JOIN channel_summary cs ON cs.tenant_id = t.id
LEFT JOIN snapshot_summary ss ON ss.tenant_id = t.id
WHERE t.id = :tenant_id;
