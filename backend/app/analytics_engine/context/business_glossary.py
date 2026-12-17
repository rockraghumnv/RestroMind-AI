"""Curated business glossary and financial semantic rules for RestroMind AI."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any


@dataclass(frozen=True)
class GlossaryTerm:
    """Structured business concept definition for Text-to-SQL grounding."""

    canonical_name: str
    aliases: tuple[str, ...]
    definition: str
    relevant_tables: tuple[str, ...]
    relevant_columns: tuple[str, ...]
    calculation_guidance: str
    related_terms: tuple[str, ...]
    warnings: tuple[str, ...]
    measure_type: str  # transaction_flow | point_in_time_snapshot | master_entity | reconciliation_metric | provenance_entity


GLOBAL_FINANCIAL_RULES: tuple[str, ...] = (
    "Never add bank settlement credits (UPI/card/aggregator/catering deposits) to POS net sales as new revenue.",
    "Never classify short or missing/pending aggregator payouts as received.",
    "Never fabricate missing payment references (preserve NULL payment_ref values).",
    "Preserve the distinction between purchase invoice_total, amount_paid, and balance_due.",
    "Never treat vendor_payable_snapshots rows as individual purchase transactions or sum across multiple as_of_date snapshots.",
    "Never describe (net_sales - purchase_invoices) as net profit; purchase invoices omit payroll, rent, utilities, and petty cash.",
    "Never assume NULL monetary values represent zero (distinguish NULL from 0.00).",
    "Preserve original source transaction values, bill labels, and truncated bank narrations verbatim.",
)


GLOSSARY_TERMS: tuple[GlossaryTerm, ...] = (
    GlossaryTerm(
        canonical_name="Gross sales",
        aliases=("gross revenue", "gross pos sales", "pre-discount sales"),
        definition="Total POS food and beverage sales value before deducting bill discounts, loyalty point redemptions, and GST.",
        relevant_tables=("daily_sales",),
        relevant_columns=("daily_sales.gross_sales", "daily_sales.sale_date", "daily_sales.channel"),
        calculation_guidance="SUM(daily_sales.gross_sales) filtered by tenant_id and requested outlet/date/channel.",
        related_terms=("Net sales", "Discounts"),
        warnings=("Gross sales includes discounts and loyalty redemptions that were not collected as cash.",),
        measure_type="transaction_flow",
    ),
    GlossaryTerm(
        canonical_name="Net sales",
        aliases=("sales", "revenue", "pos sales", "turnover", "top line"),
        definition="Core operational revenue before 5% GST, equal to gross_sales minus discounts and loyalty_redeemed.",
        relevant_tables=("daily_sales", "outlets"),
        relevant_columns=("daily_sales.net_sales", "daily_sales.total_billed", "daily_sales.gst_at_5_percent"),
        calculation_guidance="SUM(daily_sales.net_sales) for pre-GST revenue matching workbook Summary; SUM(daily_sales.total_billed) when GST-inclusive billing is explicitly requested.",
        related_terms=("Gross sales", "Discounts", "Catering receivables", "Aggregator payouts"),
        warnings=(
            "Never add bank_statement_transactions.deposit_cr or aggregator_payouts to net_sales as additional revenue.",
        ),
        measure_type="transaction_flow",
    ),
    GlossaryTerm(
        canonical_name="Discounts",
        aliases=("promo discounts", "bill discounts", "loyalty redeemed"),
        definition="Price reductions granted to customers on POS orders (separate from loyalty_redeemed points value).",
        relevant_tables=("daily_sales",),
        relevant_columns=("daily_sales.discounts", "daily_sales.loyalty_redeemed", "daily_sales.gross_sales"),
        calculation_guidance="SUM(daily_sales.discounts) for discounts; include daily_sales.loyalty_redeemed only when total promotional deductions are requested.",
        related_terms=("Gross sales", "Net sales"),
        warnings=("Discounts and loyalty_redeemed are stored in separate columns.",),
        measure_type="transaction_flow",
    ),
    GlossaryTerm(
        canonical_name="Purchase invoice amount",
        aliases=("purchases", "purchase total", "vendor bills", "procurement spend", "bill_to", "ck purchases", "staff canteen purchases"),
        definition="Total billed purchase obligation (taxable_value + cgst + sgst + igst) recorded on individual supplier invoices.",
        relevant_tables=("purchase_invoices", "vendors", "outlets"),
        relevant_columns=(
            "purchase_invoices.invoice_total",
            "purchase_invoices.taxable_value",
            "purchase_invoices.bill_to_label",
            "purchase_invoices.category",
        ),
        calculation_guidance="SUM(purchase_invoices.invoice_total) for GST-inclusive spend matching Summary; SUM(purchase_invoices.taxable_value) for pre-GST spend.",
        related_terms=("Amount paid", "Balance due", "Vendor outstanding"),
        warnings=(
            "Both 'Central Kitchen - Bommasandra' and 'Staff Canteen (CK)' link to outlets.outlet_code='CK'; group by purchase_invoices.bill_to_label to separate them.",
        ),
        measure_type="transaction_flow",
    ),
    GlossaryTerm(
        canonical_name="Amount paid",
        aliases=("paid amount", "vendor payments", "settled invoice amount"),
        definition="Cumulative payment amount settled against a purchase invoice or catering invoice.",
        relevant_tables=("purchase_invoices", "catering_invoices", "vendor_payable_snapshots"),
        relevant_columns=("purchase_invoices.amount_paid", "purchase_invoices.payment_status", "purchase_invoices.payment_ref"),
        calculation_guidance="SUM(purchase_invoices.amount_paid) for vendor bills paid; never equate amount_paid with invoice_total.",
        related_terms=("Purchase invoice amount", "Balance due", "Bank outflows"),
        warnings=(
            "10 Paid/Part paid purchase_invoices have NULL payment_ref; never fabricate missing payment references.",
            "4 bank disbursements are multi-invoice batch payments.",
        ),
        measure_type="transaction_flow",
    ),
    GlossaryTerm(
        canonical_name="Balance due",
        aliases=("unpaid invoice balance", "invoice balance due", "open bills"),
        definition="Remaining unpaid balance on an individual purchase invoice (invoice_total - amount_paid).",
        relevant_tables=("purchase_invoices", "vendors"),
        relevant_columns=("purchase_invoices.balance_due", "purchase_invoices.due_date", "purchase_invoices.payment_status"),
        calculation_guidance="SUM(purchase_invoices.balance_due) filtered by tenant_id and optional payment_status/due_date.",
        related_terms=("Purchase invoice amount", "Amount paid", "Vendor outstanding"),
        warnings=("Preserve distinction between invoice_total, amount_paid, and balance_due.",),
        measure_type="transaction_flow",
    ),
    GlossaryTerm(
        canonical_name="Vendor outstanding",
        aliases=("vendor payables", "accounts payable", "payables", "overdue payables", "aging"),
        definition="Point-in-time total unpaid balance and aging breakdown owed to each vendor as of a snapshot cutoff date.",
        relevant_tables=("vendor_payable_snapshots", "vendors", "ingestion_batches"),
        relevant_columns=(
            "vendor_payable_snapshots.as_of_date",
            "vendor_payable_snapshots.outstanding_amount",
            "vendor_payable_snapshots.not_yet_due",
            "vendor_payable_snapshots.overdue_1_30_days",
            "vendor_payable_snapshots.overdue_31_60_days",
            "vendor_payable_snapshots.overdue_61_90_days",
            "vendor_payable_snapshots.overdue_90_plus_days",
        ),
        calculation_guidance="Filter vendor_payable_snapshots to a single as_of_date (e.g. MAX(as_of_date)) before calling SUM(outstanding_amount).",
        related_terms=("Balance due", "Purchase invoice amount", "Ingestion batch"),
        warnings=(
            "Point-in-time snapshot: never treat vendor_payable_snapshots as individual invoices and never sum across different as_of_date snapshots.",
        ),
        measure_type="point_in_time_snapshot",
    ),
    GlossaryTerm(
        canonical_name="Catering receivables",
        aliases=("catering balance", "catering invoices", "event receivables", "corporate catering"),
        definition="Uncollected balance due from corporate and event catering clients (invoice_total - amount_received).",
        relevant_tables=("catering_invoices", "outlets"),
        relevant_columns=("catering_invoices.balance", "catering_invoices.invoice_total", "catering_invoices.amount_received", "catering_invoices.status", "catering_invoices.due_date"),
        calculation_guidance="SUM(catering_invoices.balance) for open receivables; filter status IN ('Overdue', 'Part paid', 'Not due') as requested.",
        related_terms=("Net sales", "Bank inflows"),
        warnings=(
            "Catering revenue is already recorded in daily_sales (channel='Catering'); do not add catering_invoices.invoice_total to daily_sales.net_sales.",
        ),
        measure_type="transaction_flow",
    ),
    GlossaryTerm(
        canonical_name="Aggregator payouts",
        aliases=("swiggy payouts", "zomato payouts", "aggregator settlements", "payout expected"),
        definition="Weekly settlement statements from Swiggy and Zomato showing net_order_value less commissions, GST on commission, penalties, ads, and TDS 194-O.",
        relevant_tables=("aggregator_payouts", "outlets"),
        relevant_columns=(
            "aggregator_payouts.payout_expected",
            "aggregator_payouts.amount_received",
            "aggregator_payouts.status",
            "aggregator_payouts.aggregator",
            "aggregator_payouts.utr",
        ),
        calculation_guidance="SUM(aggregator_payouts.payout_expected) for expected settlements; SUM(aggregator_payouts.amount_received) WHERE amount_received IS NOT NULL for received cash.",
        related_terms=("Aggregator short receipts", "Net sales", "Bank inflows"),
        warnings=(
            "Never classify Pending or Not received payouts (where amount_received IS NULL) as received.",
            "Aggregator payouts are settlements of Swiggy/Zomato POS sales, not additional revenue.",
        ),
        measure_type="reconciliation_metric",
    ),
    GlossaryTerm(
        canonical_name="Aggregator short receipts",
        aliases=("short received", "payout difference", "aggregator variance", "payout discrepancy"),
        definition="Unexplained shortfall between actual bank amount_received and payout_expected on settled aggregator statements.",
        relevant_tables=("aggregator_payouts", "outlets"),
        relevant_columns=("aggregator_payouts.difference", "aggregator_payouts.status", "aggregator_payouts.remarks", "aggregator_payouts.settlement_id"),
        calculation_guidance="SUM(ABS(difference)) WHERE status = 'Short received' for total short-receipt shortfall (matches Summary 'Aggregator short receipts').",
        related_terms=("Aggregator payouts",),
        warnings=(
            "Pending and Not received rows have NULL difference; distinguish NULL (not yet settled) from negative difference (short received).",
        ),
        measure_type="reconciliation_metric",
    ),
    GlossaryTerm(
        canonical_name="Bank inflows",
        aliases=("bank deposits", "credit transactions", "deposit_cr"),
        definition="Operating cash deposits and electronic credits arriving in company bank accounts (excluding opening balance).",
        relevant_tables=("bank_statement_transactions", "bank_accounts"),
        relevant_columns=("bank_statement_transactions.deposit_cr", "bank_statement_transactions.is_opening_balance", "bank_statement_transactions.txn_date"),
        calculation_guidance="SUM(deposit_cr) WHERE is_opening_balance IS FALSE AND deposit_cr IS NOT NULL.",
        related_terms=("Bank outflows", "Bank closing balance", "Payment channel"),
        warnings=(
            "Bank inflows include UPI/card settlements, cash deposits, and Swiggy/Zomato/catering receipts; never treat deposit_cr as sales revenue.",
            "Preserve truncated bank narrations verbatim.",
        ),
        measure_type="transaction_flow",
    ),
    GlossaryTerm(
        canonical_name="Bank outflows",
        aliases=("bank withdrawals", "debit transactions", "withdrawal_dr"),
        definition="Operating payments and debits disbursed from company bank accounts (vendors, rent, payroll, utilities, GST).",
        relevant_tables=("bank_statement_transactions", "bank_accounts"),
        relevant_columns=("bank_statement_transactions.withdrawal_dr", "bank_statement_transactions.is_opening_balance", "bank_statement_transactions.txn_date"),
        calculation_guidance="SUM(withdrawal_dr) WHERE is_opening_balance IS FALSE AND withdrawal_dr IS NOT NULL.",
        related_terms=("Bank inflows", "Bank closing balance", "Amount paid"),
        warnings=("Preserve NULL withdrawal_dr as not-a-debit rather than zero.",),
        measure_type="transaction_flow",
    ),
    GlossaryTerm(
        canonical_name="Bank closing balance",
        aliases=("bank balance", "cash at bank", "closing bank balance"),
        definition="Ending bank account cash balance at a point in time, derived from the latest statement line or opening balance + inflows - outflows.",
        relevant_tables=("bank_statement_transactions", "bank_accounts"),
        relevant_columns=("bank_statement_transactions.balance", "bank_statement_transactions.line_sequence", "bank_statement_transactions.is_opening_balance", "bank_accounts.opening_balance"),
        calculation_guidance="Select balance ORDER BY txn_date DESC, line_sequence DESC LIMIT 1 per bank_account_id, OR opening + SUM(deposit_cr) - SUM(withdrawal_dr).",
        related_terms=("Bank inflows", "Bank outflows"),
        warnings=("Never SUM(bank_statement_transactions.balance) across rows; balance is a running point-in-time figure.",),
        measure_type="point_in_time_snapshot",
    ),
    GlossaryTerm(
        canonical_name="Cash-UPI variance",
        aliases=("cash shortage", "upi variance", "closing variance", "cashier discrepancy"),
        definition="Daily closing difference between physical cash counted / payment-app UPI totals and POS-recorded cash / UPI totals.",
        relevant_tables=("cash_upi_variances", "outlets", "payment_channels", "cash_handling_accounts"),
        relevant_columns=(
            "cash_upi_variances.cash_difference",
            "cash_upi_variances.upi_difference",
            "cash_upi_variances.net_difference",
            "cash_upi_variances.cashier_remarks",
        ),
        calculation_guidance="SUM(cash_difference), SUM(upi_difference), and SUM(net_difference) per outlet or cashier (negative = shortage).",
        related_terms=("Cash-handling account", "Payment channel", "Outlet"),
        warnings=(
            "Often cash shortage offsets UPI excess when a QR payment is mistakenly rung as cash; inspect net_difference alongside cash_difference and upi_difference.",
        ),
        measure_type="reconciliation_metric",
    ),
    GlossaryTerm(
        canonical_name="Outlet",
        aliases=("branch", "restaurant", "store", "central kitchen", "ck", "staff canteen"),
        definition="Physical restaurant location or central production/canteen facility belonging to a tenant.",
        relevant_tables=("outlets",),
        relevant_columns=("outlets.outlet_code", "outlets.outlet_name", "outlets.format", "outlets.is_central_kitchen"),
        calculation_guidance="Join operational tables on (tenant_id, outlet_id) = (outlets.tenant_id, outlets.id).",
        related_terms=("Cash-handling account", "Purchase invoice amount", "Net sales"),
        warnings=("Include only active or requested outlets; Central Kitchen facility uses outlet_code='CK'.",),
        measure_type="master_entity",
    ),
    GlossaryTerm(
        canonical_name="Payment channel",
        aliases=("upi channel", "card machine", "payment gateway", "paytm", "card acquiring"),
        definition="Electronic payment collection or acquiring mechanism (e.g. UPI / QR collections, Card machines) that settles collections into a bank account.",
        relevant_tables=("payment_channels", "bank_accounts"),
        relevant_columns=("payment_channels.channel_name", "payment_channels.provider_name", "payment_channels.channel_type", "payment_channels.is_settlement_source"),
        calculation_guidance="Use payment_channels to classify electronic collection rails; join to bank_accounts via settlement_bank_account_id.",
        related_terms=("Bank inflows", "Cash-UPI variance"),
        warnings=("payment_channels are not bank_accounts; next-day settlements into bank_accounts are not separate revenue.",),
        measure_type="master_entity",
    ),
    GlossaryTerm(
        canonical_name="Cash-handling account",
        aliases=("outlet cash", "cash counter", "cash drawer", "petty cash"),
        definition="Physical outlet cash-in-hand counter account from which petty cash expenses are paid and surplus cash is periodically deposited into the bank.",
        relevant_tables=("cash_handling_accounts", "petty_cash_expenses", "cash_upi_variances", "outlets"),
        relevant_columns=("cash_handling_accounts.account_name", "cash_handling_accounts.location_scope", "petty_cash_expenses.amount"),
        calculation_guidance="Use petty_cash_expenses.amount for counter cash spend; cash_handling_accounts models the cash counter separately from bank_accounts.",
        related_terms=("Outlet", "Cash-UPI variance"),
        warnings=("Cash-handling accounts do not generate bank statement rows directly; only periodic cash deposits appear in bank_statement_transactions.",),
        measure_type="master_entity",
    ),
    GlossaryTerm(
        canonical_name="Ingestion batch",
        aliases=("import batch", "data batch", "upload batch", "lineage"),
        definition="Audit record tracking a workbook upload, SHA-256 hash, coverage period, and processing status for a tenant.",
        relevant_tables=("ingestion_batches", "vendor_payable_snapshots"),
        relevant_columns=("ingestion_batches.id", "ingestion_batches.source_name", "ingestion_batches.status", "ingestion_batches.imported_at"),
        calculation_guidance="Join vendor_payable_snapshots to ingestion_batches via (tenant_id, ingestion_batch_id) for snapshot lineage.",
        related_terms=("Vendor outstanding", "Tenant"),
        warnings=("Check status = 'completed' when reporting authoritative imported snapshots.",),
        measure_type="provenance_entity",
    ),
    GlossaryTerm(
        canonical_name="Tenant",
        aliases=("organization", "restaurant tenant", "tenant_id"),
        definition="Isolated restaurant business entity sharing the PostgreSQL database, identified by UUID tenant_id.",
        relevant_tables=("tenants",),
        relevant_columns=("tenants.id", "tenants.tenant_code", "tenants.name"),
        calculation_guidance="Always filter tenant-owned tables using server-authenticated :tenant_id parameter; never query tenants table to discover tenant IDs in LLM SQL.",
        related_terms=("Outlet", "Ingestion batch"),
        warnings=("Tenant identity must always come from authenticated application context, never from user prompts or LLM SQL.",),
        measure_type="master_entity",
    ),
    GlossaryTerm(
        canonical_name="Petty cash expense",
        aliases=("petty cash", "counter expenses", "cash voucher"),
        definition="Small day-to-day cash purchases made by outlet cashiers from the counter drawer before bank cash deposits.",
        relevant_tables=("petty_cash_expenses", "outlets", "cash_handling_accounts"),
        relevant_columns=("petty_cash_expenses.amount", "petty_cash_expenses.expense_date", "petty_cash_expenses.item", "petty_cash_expenses.bill_available"),
        calculation_guidance="SUM(petty_cash_expenses.amount) grouped by outlet or expense item.",
        related_terms=("Cash-handling account", "Outlet"),
        warnings=("Petty cash expenses are cash-counter outflows, not vendor purchase_invoices.",),
        measure_type="transaction_flow",
    ),
)


class BusinessGlossary:
    """Read-only searchable catalog of RestroMind AI financial definitions and rules."""

    def __init__(self, terms: tuple[GlossaryTerm, ...] = GLOSSARY_TERMS) -> None:
        self._terms = terms
        self._by_name = {t.canonical_name.lower(): t for t in terms}

    @property
    def terms(self) -> tuple[GlossaryTerm, ...]:
        return self._terms

    @property
    def global_financial_rules(self) -> tuple[str, ...]:
        return GLOBAL_FINANCIAL_RULES

    def get_term(self, name: str) -> GlossaryTerm | None:
        return self._by_name.get(name.strip().lower())

    def terms_for_tables(
        self,
        table_names: set[str] | list[str] | tuple[str, ...],
        *,
        primary_only: bool = True,
    ) -> tuple[GlossaryTerm, ...]:
        """Return glossary terms relevant to the provided tables.

        When primary_only is True, matches against term.relevant_tables[0] so
        shared dimensions like 'outlets' do not pull in unrelated domain terms.
        """
        tset = set(table_names)
        if primary_only:
            return tuple(
                t
                for t in self._terms
                if t.relevant_tables and t.relevant_tables[0] in tset
            )
        return tuple(t for t in self._terms if tset & set(t.relevant_tables))

    def search(self, query_text: str) -> list[tuple[int, GlossaryTerm]]:
        """Deterministically score and return matching glossary terms for a question."""
        q_low = " ".join(query_text.lower().split())
        q_tokens = {tok.strip("?,.;:!()[]{}\"'") for tok in q_low.split()}
        scored: list[tuple[int, GlossaryTerm]] = []

        for term in self._terms:
            score = 0
            cname = term.canonical_name.lower()
            if cname in q_low:
                score += 12

            best_alias_score = 0
            for alias in term.aliases:
                al = alias.lower()
                if al in q_low:
                    best_alias_score = max(best_alias_score, 10)
                else:
                    overlap = len(set(al.split()) & q_tokens)
                    if overlap:
                        best_alias_score = max(best_alias_score, 2 * overlap)
            score += best_alias_score

            cname_tokens = {t for t in cname.split() if len(t) >= 3}
            cname_overlap = len(cname_tokens & q_tokens)
            if cname_overlap:
                score += 2 * cname_overlap

            if score > 0:
                scored.append((score, term))

        scored.sort(key=lambda item: (-item[0], item[1].canonical_name))
        return scored

    def to_dict(self) -> dict[str, Any]:
        return {
            "global_financial_rules": list(GLOBAL_FINANCIAL_RULES),
            "terms": [asdict(t) for t in self._terms],
        }
