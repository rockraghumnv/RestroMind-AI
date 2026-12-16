"""Financial control reconciliation against the workbook Summary sheet and PostgreSQL."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

DEFAULT_TOLERANCE = Decimal("0.05")


@dataclass
class ReconciliationCheck:
    """Outcome of a single financial control comparison."""

    check_name: str
    source_value: Decimal
    calculated_value: Decimal
    difference: Decimal
    tolerance: Decimal
    passed: bool
    explanation: str


@dataclass
class SummaryControlTargets:
    """Structured control totals parsed from the workbook Summary sheet."""

    sales_by_outlet_total: dict[str, Decimal]
    sales_by_outlet_grand_total: Decimal | None
    sales_by_channel_total: dict[str, Decimal]
    sales_by_channel_grand_total: Decimal | None
    purchases_by_location: dict[str, dict[str, Decimal]]
    purchases_grand_total: dict[str, Decimal]
    open_balances: dict[str, Decimal]


def _to_dec(val: Any) -> Decimal:
    return Decimal(str(val)).quantize(Decimal("0.01"))


def parse_summary_sheet(summary_rows: list[list[Any]]) -> SummaryControlTargets:
    """Parse all four control sections from the Summary worksheet."""
    sales_outlet: dict[str, Decimal] = {}
    sales_outlet_total: Decimal | None = None
    sales_channel: dict[str, Decimal] = {}
    sales_channel_total: Decimal | None = None
    purchases_loc: dict[str, dict[str, Decimal]] = {}
    purchases_total: dict[str, Decimal] = {}
    open_balances: dict[str, Decimal] = {}

    section: str | None = None
    for row in summary_rows:
        col0 = str(row[0]).strip() if row and row[0] is not None else ""
        if not col0:
            continue
        low = col0.lower()
        if low == "net sales by outlet":
            section = "outlet"
            continue
        if low == "net sales by channel":
            section = "channel"
            continue
        if low.startswith("purchases by location"):
            section = "purchases"
            continue
        if low.startswith("open balances"):
            section = "open"
            continue
        if low in {"outlet", "channel", "bill to", "item"}:
            continue

        if section == "outlet" and len(row) >= 5 and row[4] is not None:
            if low == "total":
                sales_outlet_total = _to_dec(row[4])
            else:
                sales_outlet[col0] = _to_dec(row[4])
        elif section == "channel" and len(row) >= 5 and row[4] is not None:
            if low == "total":
                sales_channel_total = _to_dec(row[4])
            else:
                sales_channel[col0] = _to_dec(row[4])
        elif section == "purchases" and len(row) >= 5 and row[1] is not None:
            entry = {
                "invoices": _to_dec(row[1]),
                "invoice_total": _to_dec(row[2]),
                "paid": _to_dec(row[3]),
                "balance_due": _to_dec(row[4]),
            }
            if low == "total":
                purchases_total = entry
            else:
                purchases_loc[col0] = entry
        elif section == "open" and len(row) >= 2 and row[1] is not None:
            open_balances[col0] = _to_dec(row[1])

    return SummaryControlTargets(
        sales_by_outlet_total=sales_outlet,
        sales_by_outlet_grand_total=sales_outlet_total,
        sales_by_channel_total=sales_channel,
        sales_by_channel_grand_total=sales_channel_total,
        purchases_by_location=purchases_loc,
        purchases_grand_total=purchases_total,
        open_balances=open_balances,
    )


def _make_check(
    name: str,
    source_val: Decimal,
    calc_val: Decimal,
    explanation: str,
    tolerance: Decimal = DEFAULT_TOLERANCE,
) -> ReconciliationCheck:
    diff = (calc_val - source_val).quantize(Decimal("0.01"))
    passed = abs(diff) <= tolerance
    return ReconciliationCheck(
        check_name=name,
        source_value=source_val,
        calculated_value=calc_val,
        difference=diff,
        tolerance=tolerance,
        passed=passed,
        explanation=explanation,
    )


def reconcile_in_memory(
    targets: SummaryControlTargets,
    accepted_by_sheet: dict[str, list[dict[str, Any]]],
) -> list[ReconciliationCheck]:
    """Reconcile validated in-memory dataset totals against Summary control targets."""
    checks: list[ReconciliationCheck] = []

    ds_rows = accepted_by_sheet.get("Daily sales", [])
    pi_rows = accepted_by_sheet.get("Purchase invoices", [])
    vp_rows = accepted_by_sheet.get("Vendor payables", [])
    cat_rows = accepted_by_sheet.get("Catering invoices", [])
    agg_rows = accepted_by_sheet.get("Aggregator payouts", [])
    bs_rows = accepted_by_sheet.get("Bank statement", [])
    ba_rows = accepted_by_sheet.get("Bank accounts", [])

    # 1. Net sales by outlet & grand total
    calc_outlet_sales: dict[str, Decimal] = {}
    calc_channel_sales: dict[str, Decimal] = {}
    for r in ds_rows:
        oname = r.get("_canonical_outlet_name") or r.get("outlet")
        ch = r["channel"]
        calc_outlet_sales[oname] = calc_outlet_sales.get(oname, Decimal("0.00")) + r["net_sales"]
        calc_channel_sales[ch] = calc_channel_sales.get(ch, Decimal("0.00")) + r["net_sales"]

    for outlet_name, src_amt in targets.sales_by_outlet_total.items():
        checks.append(
            _make_check(
                f"net_sales_outlet::{outlet_name}",
                src_amt,
                calc_outlet_sales.get(outlet_name, Decimal("0.00")),
                f"3-month net_sales total for outlet {outlet_name}",
            )
        )
    if targets.sales_by_outlet_grand_total is not None:
        checks.append(
            _make_check(
                "net_sales_grand_total",
                targets.sales_by_outlet_grand_total,
                sum(calc_outlet_sales.values(), Decimal("0.00")),
                "Total net_sales across all outlets and channels",
            )
        )

    # 2. Net sales by channel
    for ch_name, src_amt in targets.sales_by_channel_total.items():
        checks.append(
            _make_check(
                f"net_sales_channel::{ch_name}",
                src_amt,
                calc_channel_sales.get(ch_name, Decimal("0.00")),
                f"3-month net_sales total for channel {ch_name}",
            )
        )

    # 3. Purchases by location (bill_to_label) + grand totals
    calc_pi_by_loc: dict[str, dict[str, Decimal]] = {}
    for r in pi_rows:
        loc = r["bill_to"]
        bucket = calc_pi_by_loc.setdefault(
            loc,
            {
                "invoices": Decimal("0.00"),
                "invoice_total": Decimal("0.00"),
                "paid": Decimal("0.00"),
                "balance_due": Decimal("0.00"),
            },
        )
        bucket["invoices"] += Decimal("1.00")
        bucket["invoice_total"] += r["invoice_total"]
        bucket["paid"] += r["amount_paid"]
        bucket["balance_due"] += r["balance_due"]

    for loc, src_metrics in targets.purchases_by_location.items():
        calc_m = calc_pi_by_loc.get(loc, {})
        checks.append(
            _make_check(
                f"purchases_total::{loc}",
                src_metrics["invoice_total"],
                calc_m.get("invoice_total", Decimal("0.00")),
                f"Purchase invoice_total for bill_to={loc}",
            )
        )

    if targets.purchases_grand_total:
        checks.append(
            _make_check(
                "purchases_invoice_count",
                targets.purchases_grand_total["invoices"],
                Decimal(len(pi_rows)).quantize(Decimal("0.01")),
                "Total purchase invoice count",
            )
        )
        checks.append(
            _make_check(
                "purchases_invoice_total",
                targets.purchases_grand_total["invoice_total"],
                sum((r["invoice_total"] for r in pi_rows), Decimal("0.00")),
                "Total purchase invoice_total across all locations",
            )
        )
        checks.append(
            _make_check(
                "purchases_amount_paid",
                targets.purchases_grand_total["paid"],
                sum((r["amount_paid"] for r in pi_rows), Decimal("0.00")),
                "Total purchase amount_paid",
            )
        )
        checks.append(
            _make_check(
                "purchases_balance_due",
                targets.purchases_grand_total["balance_due"],
                sum((r["balance_due"] for r in pi_rows), Decimal("0.00")),
                "Total purchase balance_due",
            )
        )

    # 4. Open balances
    if "Vendor payables outstanding" in targets.open_balances:
        vp_out = sum((r["outstanding"] for r in vp_rows), Decimal("0.00"))
        checks.append(
            _make_check(
                "vendor_payables_outstanding",
                targets.open_balances["Vendor payables outstanding"],
                vp_out,
                "Vendor payables snapshot outstanding sum",
            )
        )

    if "Catering receivable" in targets.open_balances:
        cat_bal = sum((r["balance"] for r in cat_rows), Decimal("0.00"))
        checks.append(
            _make_check(
                "catering_receivable",
                targets.open_balances["Catering receivable"],
                cat_bal,
                "Open catering invoice receivables balance",
            )
        )

    if "Aggregator payouts not yet received" in targets.open_balances:
        agg_pending = sum(
            (
                r["payout_expected"]
                for r in agg_rows
                if r["status"] in {"Not received", "Pending - not yet due"}
            ),
            Decimal("0.00"),
        )
        checks.append(
            _make_check(
                "aggregator_payouts_not_yet_received",
                targets.open_balances["Aggregator payouts not yet received"],
                agg_pending,
                "Aggregator payouts pending or not received",
            )
        )

    if "Aggregator short receipts" in targets.open_balances:
        agg_short = sum(
            (
                abs(r["difference"])
                for r in agg_rows
                if r["status"] == "Short received" and r.get("difference") is not None
            ),
            Decimal("0.00"),
        )
        checks.append(
            _make_check(
                "aggregator_short_receipts",
                targets.open_balances["Aggregator short receipts"],
                agg_short,
                "Absolute short-receipt difference on aggregator payouts",
            )
        )

    # 5. Bank opening & closing balance
    main_bank_opening = next(
        (
            r["opening_balance_1_sep_2026"]
            for r in ba_rows
            if r["type"] == "Current account"
        ),
        Decimal("0.00"),
    )
    stmt_opening = next(
        (
            r["balance"]
            for r in bs_rows
            if (r.get("narration") or "").strip().upper() == "OPENING BALANCE"
        ),
        Decimal("0.00"),
    )
    checks.append(
        _make_check(
            "bank_opening_balance",
            main_bank_opening,
            stmt_opening,
            "Bank accounts opening_balance vs Bank statement OPENING BALANCE row",
        )
    )
    if "Bank closing balance" in targets.open_balances and bs_rows:
        total_cr = sum((r.get("deposit_cr") or Decimal("0.00") for r in bs_rows), Decimal("0.00"))
        total_dr = sum((r.get("withdrawal_dr") or Decimal("0.00") for r in bs_rows), Decimal("0.00"))
        calc_closing = stmt_opening + total_cr - total_dr
        checks.append(
            _make_check(
                "bank_closing_balance",
                targets.open_balances["Bank closing balance"],
                calc_closing,
                "Opening balance + deposits - withdrawals vs Summary closing balance",
            )
        )

    return checks


def reconcile_from_database(
    session: Session,
    tenant_id: uuid.UUID,
    targets: SummaryControlTargets,
) -> list[ReconciliationCheck]:
    """Re-run core financial reconciliation checks directly against PostgreSQL tables."""
    checks: list[ReconciliationCheck] = []

    db_net_sales = session.execute(
        text(
            "SELECT COALESCE(SUM(net_sales), 0)::NUMERIC(14,2) "
            "FROM daily_sales WHERE tenant_id = :tid"
        ),
        {"tid": tenant_id},
    ).scalar_one()
    if targets.sales_by_outlet_grand_total is not None:
        checks.append(
            _make_check(
                "db::net_sales_grand_total",
                targets.sales_by_outlet_grand_total,
                Decimal(db_net_sales),
                "PostgreSQL SUM(daily_sales.net_sales)",
            )
        )

    db_pi = session.execute(
        text(
            "SELECT COUNT(*)::NUMERIC(14,2) AS cnt, "
            "COALESCE(SUM(invoice_total), 0)::NUMERIC(14,2) AS tot, "
            "COALESCE(SUM(amount_paid), 0)::NUMERIC(14,2) AS paid, "
            "COALESCE(SUM(balance_due), 0)::NUMERIC(14,2) AS bal "
            "FROM purchase_invoices WHERE tenant_id = :tid"
        ),
        {"tid": tenant_id},
    ).mappings().one()
    if targets.purchases_grand_total:
        checks.append(
            _make_check(
                "db::purchases_invoice_total",
                targets.purchases_grand_total["invoice_total"],
                Decimal(db_pi["tot"]),
                "PostgreSQL SUM(purchase_invoices.invoice_total)",
            )
        )
        checks.append(
            _make_check(
                "db::purchases_balance_due",
                targets.purchases_grand_total["balance_due"],
                Decimal(db_pi["bal"]),
                "PostgreSQL SUM(purchase_invoices.balance_due)",
            )
        )

    db_vp = session.execute(
        text(
            "SELECT COALESCE(SUM(outstanding_amount), 0)::NUMERIC(14,2) "
            "FROM vendor_payable_snapshots WHERE tenant_id = :tid"
        ),
        {"tid": tenant_id},
    ).scalar_one()
    if "Vendor payables outstanding" in targets.open_balances:
        checks.append(
            _make_check(
                "db::vendor_payables_outstanding",
                targets.open_balances["Vendor payables outstanding"],
                Decimal(db_vp),
                "PostgreSQL SUM(vendor_payable_snapshots.outstanding_amount)",
            )
        )

    db_cat = session.execute(
        text(
            "SELECT COALESCE(SUM(balance), 0)::NUMERIC(14,2) "
            "FROM catering_invoices WHERE tenant_id = :tid"
        ),
        {"tid": tenant_id},
    ).scalar_one()
    if "Catering receivable" in targets.open_balances:
        checks.append(
            _make_check(
                "db::catering_receivable",
                targets.open_balances["Catering receivable"],
                Decimal(db_cat),
                "PostgreSQL SUM(catering_invoices.balance)",
            )
        )

    db_agg_pending = session.execute(
        text(
            "SELECT COALESCE(SUM(payout_expected), 0)::NUMERIC(14,2) "
            "FROM aggregator_payouts WHERE tenant_id = :tid "
            "AND status IN ('Not received', 'Pending - not yet due')"
        ),
        {"tid": tenant_id},
    ).scalar_one()
    if "Aggregator payouts not yet received" in targets.open_balances:
        checks.append(
            _make_check(
                "db::aggregator_payouts_not_yet_received",
                targets.open_balances["Aggregator payouts not yet received"],
                Decimal(db_agg_pending),
                "PostgreSQL pending aggregator payouts",
            )
        )

    db_bank = session.execute(
        text(
            "SELECT "
            "COALESCE(MAX(balance) FILTER (WHERE is_opening_balance IS TRUE), 0)::NUMERIC(14,2) "
            "+ COALESCE(SUM(deposit_cr) FILTER (WHERE is_opening_balance IS FALSE), 0)::NUMERIC(14,2) "
            "- COALESCE(SUM(withdrawal_dr) FILTER (WHERE is_opening_balance IS FALSE), 0)::NUMERIC(14,2) "
            "FROM bank_statement_transactions WHERE tenant_id = :tid"
        ),
        {"tid": tenant_id},
    ).scalar_one()
    if "Bank closing balance" in targets.open_balances:
        checks.append(
            _make_check(
                "db::bank_closing_balance",
                targets.open_balances["Bank closing balance"],
                Decimal(db_bank),
                "PostgreSQL bank ledger opening + deposits - withdrawals",
            )
        )

    return checks
