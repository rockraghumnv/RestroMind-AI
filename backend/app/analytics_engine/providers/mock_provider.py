"""Deterministic schema-context-aware Mock LLM Provider for offline Stage 2 tests."""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel

from .base import (
    LLMMessage,
    LLMProvider,
    LLMResponse,
    ModelConfig,
    TokenUsage,
)

MockResponder = Callable[[Sequence[LLMMessage], type[BaseModel] | None], LLMResponse | Exception]


@dataclass(frozen=True)
class MockCallRecord:
    """Audit record of a single MockLLMProvider invocation for test inspection."""

    call_index: int
    task_type: str
    response_schema_name: str | None
    messages: tuple[LLMMessage, ...]
    model_config: ModelConfig
    usage: TokenUsage


def _extract_json_envelope(user_content: str) -> dict[str, Any]:
    """Extract the embedded JSON payload block from Context/SQL prompts."""
    for marker in ("Context Envelope (JSON):\n", "Verified Schema Context (JSON):\n"):
        idx = user_content.find(marker)
        if idx != -1:
            return json.loads(user_content[idx + len(marker) :])
    raise ValueError("Unable to locate JSON envelope in mock prompt.")


def _extract_question_text(user_content: str, envelope: dict[str, Any]) -> str:
    if envelope.get("user_question"):
        return str(envelope["user_question"])
    m = re.search(r"<user_question>(.*?)</user_question>", user_content, flags=re.DOTALL)
    if m:
        return m.group(1)
    qa = envelope.get("question_analysis") or envelope.get("qa") or {}
    return str(qa.get("original_question", ""))


def _find_col(cols_by_table: dict[str, list[dict[str, Any]]], table: str, name: str) -> bool:
    return any((c.get("column_name") or c.get("col")) == name for c in cols_by_table.get(table, []))


def _first_date_col(cols_by_table: dict[str, list[dict[str, Any]]], table: str) -> str | None:
    preferred = (
        "sale_date",
        "invoice_date",
        "payout_date",
        "expense_date",
        "txn_date",
        "variance_date",
        "event_date",
        "as_of_date",
        "due_date",
    )
    available = {c.get("column_name") or c.get("col") for c in cols_by_table.get(table, [])}
    for cand in preferred:
        if cand in available:
            return cand
    return None


def _simulate_context_decision(envelope: dict[str, Any], raw_user_content: str = "") -> dict[str, Any]:
    qa = envelope.get("question_analysis") or envelope.get("qa") or {}
    q_low = _extract_question_text(raw_user_content, envelope).lower()
    stage1 = envelope.get("stage1_context") or envelope.get("stage1") or {}

    candidate_tables = [t.get("table_name") or t.get("table") for t in stage1["candidate_tables"]]
    candidate_cols: dict[str, list[dict[str, Any]]] = stage1["candidate_columns"]
    relationships = stage1["relationships"]
    ambiguities = stage1["ambiguities"]

    # Prune unrequested optional intermediate table `cash_handling_accounts` when asking
    # purely for outlet-wise multi-fact comparisons (direct 1-hop outlet FKs are cleaner).
    explicit_cash_account = any(
        w in q_low for w in ("cash account", "cash-handling", "cash handling", "cashier", "custodian")
    )
    selected_tables = [
        t
        for t in candidate_tables
        if not (t == "cash_handling_accounts" and not explicit_cash_account and "outlets" in candidate_tables)
    ]

    selected_set = set(selected_tables)
    selected_cols: dict[str, list[str]] = {
        t: [c.get("column_name") or c.get("col") for c in candidate_cols.get(t, [])]
        for t in selected_tables
    }
    selected_rels = [
        r.get("constraint_name") or r.get("fk")
        for r in relationships
        if (r.get("source_table") or r.get("src")) in selected_set
        and (r.get("target_table") or r.get("tgt")) in selected_set
    ]

    fact_tables = [
        t.get("table_name") or t.get("table")
        for t in stage1["candidate_tables"]
        if (t.get("table_name") or t.get("table")) in selected_set
        and (t.get("snapshot_nature") or t.get("nature")) == "transactional"
    ]
    snapshot_tables = [
        t.get("table_name") or t.get("table")
        for t in stage1["candidate_tables"]
        if (t.get("table_name") or t.get("table")) in selected_set
        and (t.get("snapshot_nature") or t.get("nature")) == "snapshot"
    ]

    if snapshot_tables:
        grain = "latest_snapshot_date"
    elif len(fact_tables) >= 2:
        grain = "independent_cte_per_fact"
    elif qa.get("dimensions"):
        grain = f"grouped_by_{'_'.join(qa['dimensions'])}"
    else:
        grain = "filtered_detail_rows"

    blocking: list[dict[str, Any]] = []
    assumptions: list[str] = []

    for amb in ambiguities:
        code = amb["code"]
        if code in {"AMBIGUOUS_CATERING_SOURCE", "NO_TABLES_MATCHED"}:
            blocking.append({**amb, "blocking": True})
        elif code == "REVENUE_VS_SETTLEMENT_SEPARATION":
            blocking.append({**amb, "blocking": True})
        elif code.startswith("AMBIGUOUS_JOIN_PATH::"):
            involved = set(amb.get("involved_tables", []))
            scoped_paths = [
                opt
                for opt in amb.get("clarification_options", [])
                if {node.strip() for node in opt.split("->")}.issubset(selected_set)
            ]
            if involved.issubset(selected_set) and len(scoped_paths) > 1:
                blocking.append({**amb, "blocking": True})
        elif code == "AMBIGUOUS_VENDOR_PAYABLE_GRAIN":
            overdue_or_aging = any(w in q_low for w in ("overdue", "aging", "snapshot", "as of"))
            bill_specific = any(w in q_low for w in ("invoice", "bill", "by outlet"))
            if overdue_or_aging and "vendor_payable_snapshots" in selected_set and not bill_specific:
                assumptions.append(
                    "Resolved payable aging against the latest vendor_payable_snapshots.as_of_date rather than purchase_invoices."
                )
            else:
                blocking.append({**amb, "blocking": True})
        elif code == "CK_BILL_TO_CONSOLIDATION":
            assumptions.append(
                "Aggregated across outlets where outlets.outlet_code='CK' consolidates 'Central Kitchen - Bommasandra' and 'Staff Canteen (CK)'; bill-to split requires purchase_invoices.bill_to_label."
            )

    return {
        "selected_tables": selected_tables,
        "selected_columns": selected_cols,
        "selected_relationships": selected_rels,
        "aggregation_grain": grain,
        "blocking_ambiguities": blocking,
        "non_blocking_assumptions": assumptions,
        "reasoning": f"Selected {len(selected_tables)} table(s) at grain='{grain}' with {len(blocking)} blocking ambiguity/ambiguities.",
    }


def _extract_table_names(ctx: dict[str, Any]) -> set[str]:
    raw_tables = ctx.get("relevant_tables") or ctx.get("tables") or []
    return {
        (t.get("table_name") or t.get("table")) if isinstance(t, dict) else str(t)
        for t in raw_tables
    }


def _build_multi_fact_outlet_sql(
    ctx: dict[str, Any],
    qa: dict[str, Any],
    cols_by_table: dict[str, list[dict[str, Any]]],
) -> dict[str, Any]:
    tables = _extract_table_names(ctx)
    date_range = qa.get("date_range") or {}
    params: dict[str, Any] = {}
    has_dates = bool(date_range.get("start_date") and date_range.get("end_date_exclusive"))
    if has_dates:
        params["start_date"] = date_range["start_date"]
        params["end_date"] = date_range["end_date_exclusive"]

    ctes: list[str] = []
    select_cols = ["    o.outlet_code", "    o.outlet_name"]
    joins: list[str] = []
    used_cols: dict[str, list[str]] = {"outlets": ["tenant_id", "id", "outlet_code", "outlet_name"]}

    if "daily_sales" in tables:
        date_col = _first_date_col(cols_by_table, "daily_sales") or "sale_date"
        where_extra = (
            f"\n      AND ds.{date_col} >= :start_date\n      AND ds.{date_col} < :end_date"
            if has_dates
            else ""
        )
        ctes.append(
            f"""sales_agg AS (
    SELECT
        ds.tenant_id,
        ds.outlet_id,
        COALESCE(SUM(ds.net_sales), 0)::NUMERIC(14, 2) AS net_sales_total
    FROM daily_sales ds
    WHERE ds.tenant_id = :tenant_id{where_extra}
    GROUP BY ds.tenant_id, ds.outlet_id
)"""
        )
        select_cols.append("    COALESCE(sa.net_sales_total, 0)::NUMERIC(14, 2) AS net_sales_total")
        joins.append("LEFT JOIN sales_agg sa ON sa.tenant_id = o.tenant_id AND sa.outlet_id = o.id")
        used_cols["daily_sales"] = ["tenant_id", "outlet_id", "net_sales", *([date_col] if has_dates else [])]

    if "purchase_invoices" in tables:
        date_col = "invoice_date" if _find_col(cols_by_table, "purchase_invoices", "invoice_date") else (_first_date_col(cols_by_table, "purchase_invoices") or "invoice_date")
        where_extra = (
            f"\n      AND pi.{date_col} >= :start_date\n      AND pi.{date_col} < :end_date"
            if has_dates
            else ""
        )
        ctes.append(
            f"""purchases_agg AS (
    SELECT
        pi.tenant_id,
        pi.outlet_id,
        COALESCE(SUM(pi.invoice_total), 0)::NUMERIC(14, 2) AS purchases_total
    FROM purchase_invoices pi
    WHERE pi.tenant_id = :tenant_id{where_extra}
    GROUP BY pi.tenant_id, pi.outlet_id
)"""
        )
        select_cols.append("    COALESCE(pa.purchases_total, 0)::NUMERIC(14, 2) AS purchases_total")
        joins.append("LEFT JOIN purchases_agg pa ON pa.tenant_id = o.tenant_id AND pa.outlet_id = o.id")
        used_cols["purchase_invoices"] = ["tenant_id", "outlet_id", "invoice_total", *([date_col] if has_dates else [])]

    if "petty_cash_expenses" in tables:
        date_col = _first_date_col(cols_by_table, "petty_cash_expenses") or "expense_date"
        where_extra = (
            f"\n      AND pce.{date_col} >= :start_date\n      AND pce.{date_col} < :end_date"
            if has_dates
            else ""
        )
        ctes.append(
            f"""petty_cash_agg AS (
    SELECT
        pce.tenant_id,
        pce.outlet_id,
        COALESCE(SUM(pce.amount), 0)::NUMERIC(14, 2) AS petty_cash_total
    FROM petty_cash_expenses pce
    WHERE pce.tenant_id = :tenant_id{where_extra}
    GROUP BY pce.tenant_id, pce.outlet_id
)"""
        )
        select_cols.append("    COALESCE(pca.petty_cash_total, 0)::NUMERIC(14, 2) AS petty_cash_total")
        joins.append("LEFT JOIN petty_cash_agg pca ON pca.tenant_id = o.tenant_id AND pca.outlet_id = o.id")
        used_cols["petty_cash_expenses"] = ["tenant_id", "outlet_id", "amount", *([date_col] if has_dates else [])]

    cte_block = ",\n".join(ctes)
    sel_block = ",\n".join(select_cols)
    join_block = "\n".join(joins)
    sql = (
        f"WITH {cte_block}\n"
        f"SELECT\n{sel_block}\n"
        f"FROM outlets o\n{join_block}\n"
        "WHERE o.tenant_id = :tenant_id\n"
        "ORDER BY o.outlet_code ASC"
    )
    return {
        "interpreted_intent": f"Outlet-wise multi-fact comparison ({', '.join(sorted(used_cols.keys() - {'outlets'}))}) using independent CTE pre-aggregation.",
        "sql_query": sql,
        "parameters": params,
        "used_tables": sorted(used_cols.keys()),
        "used_columns": used_cols,
        "explanation": "Aggregates each 1:N fact table independently by (tenant_id, outlet_id) before joining to outlets so totals do not multiply across facts.",
        "assumptions": ["Returns zero via COALESCE only where an active outlet had no matching fact rows in the period."],
    }


def _build_bank_summary_sql(
    ctx: dict[str, Any],
    qa: dict[str, Any],
    cols_by_table: dict[str, list[dict[str, Any]]],
) -> dict[str, Any]:
    tables = _extract_table_names(ctx)
    date_range = qa.get("date_range") or {}
    params: dict[str, Any] = {}
    has_dates = bool(date_range.get("start_date") and date_range.get("end_date_exclusive"))
    date_filter = ""
    if has_dates:
        params["start_date"] = date_range["start_date"]
        params["end_date"] = date_range["end_date_exclusive"]
        date_filter = "\n      AND bst.txn_date >= :start_date\n      AND bst.txn_date < :end_date"

    join_ba = "bank_accounts" in tables
    sql = f"""WITH cash_flows AS (
    SELECT
        bst.tenant_id,
        bst.bank_account_id,
        SUM(bst.deposit_cr) FILTER (WHERE bst.deposit_cr IS NOT NULL)::NUMERIC(14, 2) AS total_inflows,
        SUM(bst.withdrawal_dr) FILTER (WHERE bst.withdrawal_dr IS NOT NULL)::NUMERIC(14, 2) AS total_outflows
    FROM bank_statement_transactions bst
    WHERE bst.tenant_id = :tenant_id
      AND bst.is_opening_balance IS FALSE{date_filter}
    GROUP BY bst.tenant_id, bst.bank_account_id
),
latest_balance AS (
    SELECT
        bst.tenant_id,
        bst.bank_account_id,
        bst.balance AS closing_balance,
        bst.txn_date AS closing_balance_date,
        ROW_NUMBER() OVER (
            PARTITION BY bst.tenant_id, bst.bank_account_id
            ORDER BY bst.txn_date DESC, bst.line_sequence DESC
        ) AS rn
    FROM bank_statement_transactions bst
    WHERE bst.tenant_id = :tenant_id{date_filter}
)
SELECT
    {"ba.account_name,\n    ba.bank_name,\n    " if join_ba else ""}lb.closing_balance,
    lb.closing_balance_date,
    cf.total_inflows,
    cf.total_outflows
FROM {"bank_accounts ba\nJOIN latest_balance lb ON lb.tenant_id = ba.tenant_id AND lb.bank_account_id = ba.id" if join_ba else "latest_balance lb"}
LEFT JOIN cash_flows cf
  ON cf.tenant_id = lb.tenant_id
 AND cf.bank_account_id = lb.bank_account_id
WHERE {"ba" if join_ba else "lb"}.tenant_id = :tenant_id
  AND lb.rn = 1
ORDER BY {"ba.account_name" if join_ba else "lb.bank_account_id"} ASC"""

    used_cols: dict[str, list[str]] = {
        "bank_statement_transactions": [
            "tenant_id",
            "bank_account_id",
            "is_opening_balance",
            "deposit_cr",
            "withdrawal_dr",
            "balance",
            "txn_date",
            "line_sequence",
        ]
    }
    if join_ba:
        used_cols["bank_accounts"] = ["tenant_id", "id", "account_name", "bank_name"]

    return {
        "interpreted_intent": "Bank closing balance (latest running balance) alongside operating inflows and outflows.",
        "sql_query": sql,
        "parameters": params,
        "used_tables": sorted(used_cols.keys()),
        "used_columns": used_cols,
        "explanation": "Excludes opening-balance rows when summing inflows/outflows, preserves NULL withdrawal_dr/deposit_cr as non-cash-movement rows, and derives closing balance from the latest ordered transaction rather than SUM(balance).",
        "assumptions": ["Deposits (deposit_cr) include prior sales settlements and are not summed with POS revenue."],
    }


def _build_vendor_snapshot_sql(ctx: dict[str, Any], qa: dict[str, Any]) -> dict[str, Any]:
    tables = _extract_table_names(ctx)
    join_vendors = "vendors" in tables
    sql = f"""WITH latest_snapshot AS (
    SELECT
        tenant_id,
        MAX(as_of_date) AS latest_as_of_date
    FROM vendor_payable_snapshots
    WHERE tenant_id = :tenant_id
    GROUP BY tenant_id
)
SELECT
    {"v.vendor_code,\n    v.vendor_name,\n    " if join_vendors else ""}vps.as_of_date,
    vps.outstanding_amount,
    vps.not_yet_due,
    (
        vps.overdue_1_30_days
        + vps.overdue_31_60_days
        + vps.overdue_61_90_days
        + vps.overdue_90_plus_days
    )::NUMERIC(14, 2) AS total_overdue_amount,
    vps.overdue_1_30_days,
    vps.overdue_31_60_days,
    vps.overdue_61_90_days,
    vps.overdue_90_plus_days
FROM vendor_payable_snapshots vps
JOIN latest_snapshot ls
  ON ls.tenant_id = vps.tenant_id
 AND ls.latest_as_of_date = vps.as_of_date
{"JOIN vendors v ON v.tenant_id = vps.tenant_id AND v.id = vps.vendor_id" if join_vendors else ""}
WHERE vps.tenant_id = :tenant_id
ORDER BY vps.outstanding_amount DESC"""

    used_cols: dict[str, list[str]] = {
        "vendor_payable_snapshots": [
            "tenant_id",
            "vendor_id",
            "as_of_date",
            "outstanding_amount",
            "not_yet_due",
            "overdue_1_30_days",
            "overdue_31_60_days",
            "overdue_61_90_days",
            "overdue_90_plus_days",
        ]
    }
    if join_vendors:
        used_cols["vendors"] = ["tenant_id", "id", "vendor_code", "vendor_name"]

    return {
        "interpreted_intent": "Vendor outstanding and overdue aging balances from the latest point-in-time snapshot.",
        "sql_query": sql,
        "parameters": {},
        "used_tables": sorted(used_cols.keys()),
        "used_columns": used_cols,
        "explanation": "Filters vendor_payable_snapshots to the latest single as_of_date before reporting outstanding and overdue aging buckets so point-in-time snapshots are never summed across dates.",
        "assumptions": ["Reflects balances as of the latest imported snapshot as_of_date."],
    }


def _build_aggregator_sql(ctx: dict[str, Any], qa: dict[str, Any]) -> dict[str, Any]:
    tables = _extract_table_names(ctx)
    join_outlets = "outlets" in tables
    filters = set(qa.get("filters", []))
    params: dict[str, Any] = {}
    extra_clauses: list[str] = []

    aggs = []
    if "aggregator:swiggy" in filters:
        aggs.append("swiggy")
    if "aggregator:zomato" in filters:
        aggs.append("zomato")
    if aggs:
        params["aggregators"] = aggs
        extra_clauses.append("LOWER(ap.aggregator) = ANY(:aggregators)")

    condition_parts = ["ap.amount_received IS NULL"]
    if "status:short_received" in filters:
        params["zero_diff"] = 0
        condition_parts.append("(ap.difference IS NOT NULL AND ap.difference < :zero_diff)")
    extra_clauses.append(f"({' OR '.join(condition_parts)})")

    date_range = qa.get("date_range") or {}
    if date_range.get("start_date") and date_range.get("end_date_exclusive"):
        params["start_date"] = date_range["start_date"]
        params["end_date"] = date_range["end_date_exclusive"]
        extra_clauses.extend(["ap.payout_date >= :start_date", "ap.payout_date < :end_date"])

    where_extra = "\n  AND ".join(extra_clauses)
    sql = f"""SELECT
    {"o.outlet_code,\n    o.outlet_name,\n    " if join_outlets else ""}ap.aggregator,
    ap.settlement_id,
    ap.payout_date,
    ap.payout_expected,
    ap.amount_received,
    ap.difference,
    ap.status
FROM aggregator_payouts ap
{"JOIN outlets o ON o.tenant_id = ap.tenant_id AND o.id = ap.outlet_id" if join_outlets else ""}
WHERE ap.tenant_id = :tenant_id
  AND {where_extra}
ORDER BY ap.payout_date DESC, ap.aggregator ASC"""

    used_cols: dict[str, list[str]] = {
        "aggregator_payouts": [
            "tenant_id",
            "outlet_id",
            "aggregator",
            "settlement_id",
            "payout_date",
            "payout_expected",
            "amount_received",
            "difference",
            "status",
        ]
    }
    if join_outlets:
        used_cols["outlets"] = ["tenant_id", "id", "outlet_code", "outlet_name"]

    return {
        "interpreted_intent": "Swiggy and Zomato payout statements with short receipts or pending/unreceived settlements.",
        "sql_query": sql,
        "parameters": params,
        "used_tables": sorted(used_cols.keys()),
        "used_columns": used_cols,
        "explanation": "Preserves NULL amount_received and NULL difference explicitly to separate pending/not-received rows from settled short-received payouts.",
        "assumptions": ["Pending and Not received statements remain NULL rather than coalesced to 0."],
    }


def _build_catering_invoices_sql(ctx: dict[str, Any], qa: dict[str, Any]) -> dict[str, Any]:
    tables = _extract_table_names(ctx)
    join_outlets = "outlets" in tables
    params: dict[str, Any] = {"min_open_balance": 0}

    date_range = qa.get("date_range") or {}
    date_clause = ""
    if date_range.get("start_date") and date_range.get("end_date_exclusive"):
        params["start_date"] = date_range["start_date"]
        params["end_date"] = date_range["end_date_exclusive"]
        date_clause = "\n  AND ci.invoice_date >= :start_date\n  AND ci.invoice_date < :end_date"

    sql = f"""SELECT
    {"o.outlet_code,\n    o.outlet_name,\n    " if join_outlets else ""}ci.invoice_no,
    ci.client_name,
    ci.invoice_date,
    ci.event_date,
    ci.due_date,
    ci.invoice_total,
    ci.amount_received,
    ci.balance,
    ci.status
FROM catering_invoices ci
{"JOIN outlets o ON o.tenant_id = ci.tenant_id AND o.id = ci.outlet_id" if join_outlets else ""}
WHERE ci.tenant_id = :tenant_id
  AND ci.balance > :min_open_balance{date_clause}
ORDER BY ci.due_date ASC"""

    used_cols: dict[str, list[str]] = {
        "catering_invoices": [
            "tenant_id",
            "outlet_id",
            "invoice_no",
            "client_name",
            "invoice_date",
            "event_date",
            "due_date",
            "invoice_total",
            "amount_received",
            "balance",
            "status",
        ]
    }
    if join_outlets:
        used_cols["outlets"] = ["tenant_id", "id", "outlet_code", "outlet_name"]

    return {
        "interpreted_intent": "List unpaid B2B catering invoices with open receivable balances.",
        "sql_query": sql,
        "parameters": params,
        "used_tables": sorted(used_cols.keys()),
        "used_columns": used_cols,
        "explanation": "Queries catering_invoices directly for unpaid receivables without double-counting against daily_sales POS revenue.",
        "assumptions": ["Open receivables are rows with balance > 0."],
    }


_FACT_GROUPED_SPECS: dict[str, dict[str, Any]] = {
    "daily_sales": {
        "alias": "ds",
        "date_col": "sale_date",
        "metrics": [("net_sales", "SUM(ds.net_sales)::NUMERIC(14, 2) AS total_net_sales")],
        "optional_dim": "channel",
        "intent": "Net sales grouped by outlet",
        "explanation": "Joins daily_sales to outlets via composite tenant FK and aggregates net_sales across the requested dimensions.",
        "assumptions": ["Uses net_sales (POS revenue after discounts, before GST) rather than settlement receipts."],
    },
    "purchase_invoices": {
        "alias": "pi",
        "date_col": "invoice_date",
        "metrics": [
            ("id", "COUNT(pi.id) AS invoice_count"),
            ("invoice_total", "SUM(pi.invoice_total)::NUMERIC(14, 2) AS total_invoiced"),
            ("amount_paid", "SUM(pi.amount_paid)::NUMERIC(14, 2) AS total_paid"),
            ("balance_due", "SUM(pi.balance_due)::NUMERIC(14, 2) AS total_balance_due"),
        ],
        "optional_dim": None,
        "intent": "Compare purchase invoice totals across outlets",
        "explanation": "Joins purchase_invoices to outlets via composite tenant FK and aggregates invoice totals, payments, and balances by outlet.",
        "assumptions": ["outlets.outlet_code='CK' aggregates Central Kitchen - Bommasandra and Staff Canteen (CK) together."],
    },
    "petty_cash_expenses": {
        "alias": "pce",
        "date_col": "expense_date",
        "metrics": [
            ("id", "COUNT(pce.id) AS expense_count"),
            ("amount", "SUM(pce.amount)::NUMERIC(14, 2) AS total_petty_cash"),
        ],
        "optional_dim": None,
        "intent": "Petty cash expenses grouped by outlet",
        "explanation": "Joins petty_cash_expenses directly to outlets via composite tenant FK and sums counter cash spend.",
        "assumptions": ["Counter petty cash spend is separate from vendor purchase_invoices."],
    },
    "cash_upi_variances": {
        "alias": "cuv",
        "date_col": "variance_date",
        "metrics": [
            ("cash_difference", "SUM(cuv.cash_difference)::NUMERIC(14, 2) AS total_cash_diff"),
            ("upi_difference", "SUM(cuv.upi_difference)::NUMERIC(14, 2) AS total_upi_diff"),
            ("net_difference", "SUM(cuv.net_difference)::NUMERIC(14, 2) AS total_net_diff"),
        ],
        "optional_dim": None,
        "intent": "Cash and UPI reconciliation variances grouped by outlet",
        "explanation": "Joins cash_upi_variances directly to outlets via composite tenant FK and summarizes cash/UPI variances.",
        "assumptions": ["Positive vs negative differences indicate overages vs shortages."],
    },
}


def _build_grouped_fact_outlet_sql(
    ctx: dict[str, Any],
    qa: dict[str, Any],
    cols_by_table: dict[str, list[dict[str, Any]]],
) -> dict[str, Any]:
    tables = _extract_table_names(ctx)
    fact_tbl = next((t for t in _FACT_GROUPED_SPECS if t in tables), None)
    if fact_tbl is None:
        return {
            "interpreted_intent": "List outlets for tenant.",
            "sql_query": "SELECT o.outlet_code, o.outlet_name, o.format\nFROM outlets o\nWHERE o.tenant_id = :tenant_id\nORDER BY o.outlet_code ASC",
            "parameters": {},
            "used_tables": ["outlets"],
            "used_columns": {"outlets": ["tenant_id", "outlet_code", "outlet_name", "format"]},
            "explanation": "Lists permitted outlet master records scoped by tenant_id.",
            "assumptions": [],
        }

    spec = _FACT_GROUPED_SPECS[fact_tbl]
    alias = spec["alias"]
    date_col = (
        spec["date_col"]
        if _find_col(cols_by_table, fact_tbl, spec["date_col"])
        else (_first_date_col(cols_by_table, fact_tbl) or spec["date_col"])
    )

    params: dict[str, Any] = {}
    date_range = qa.get("date_range") or {}
    has_dates = bool(date_range.get("start_date") and date_range.get("end_date_exclusive"))
    if has_dates:
        params["start_date"] = date_range["start_date"]
        params["end_date"] = date_range["end_date_exclusive"]

    group_dims = ["o.outlet_code", "o.outlet_name"]
    used_fact_cols = ["tenant_id", "outlet_id"]
    select_extra = ""

    opt_dim = spec["optional_dim"]
    if opt_dim and opt_dim in qa.get("dimensions", []) and _find_col(cols_by_table, fact_tbl, opt_dim):
        group_dims.append(f"{alias}.{opt_dim}")
        select_extra = f"\n    {alias}.{opt_dim},"
        used_fact_cols.append(opt_dim)
        intent = f"{spec['intent']} and {opt_dim}."
    else:
        intent = f"{spec['intent']}."

    metric_exprs: list[str] = []
    for col_name, expr in spec["metrics"]:
        if _find_col(cols_by_table, fact_tbl, col_name):
            metric_exprs.append(expr)
            if col_name not in used_fact_cols:
                used_fact_cols.append(col_name)

    if has_dates:
        used_fact_cols.append(date_col)

    where_date = (
        f"\n  AND {alias}.{date_col} >= :start_date\n  AND {alias}.{date_col} < :end_date"
        if has_dates
        else ""
    )

    # Top-N entity ranking combined with sub-dimension breakdown (e.g. top 5 outlets + channel):
    # rank entities by entity total first, then break down by sub-dimension cleanly.
    if qa.get("limit") and opt_dim and opt_dim in qa.get("dimensions", []) and fact_tbl == "daily_sales":
        params["row_limit"] = int(qa["limit"])
        sql = f"""WITH top_outlets AS (
    SELECT
        o.tenant_id,
        o.id AS outlet_id,
        o.outlet_code,
        o.outlet_name,
        SUM(ds.net_sales)::NUMERIC(14, 2) AS entity_total_net_sales
    FROM daily_sales ds
    JOIN outlets o
      ON o.tenant_id = ds.tenant_id
     AND o.id = ds.outlet_id
    WHERE ds.tenant_id = :tenant_id{where_date}
    GROUP BY o.tenant_id, o.id, o.outlet_code, o.outlet_name
    ORDER BY entity_total_net_sales DESC, o.outlet_name ASC
    LIMIT :row_limit
)
SELECT
    t.outlet_code,
    t.outlet_name,
    ds.channel,
    SUM(ds.net_sales)::NUMERIC(14, 2) AS channel_net_sales,
    t.entity_total_net_sales
FROM top_outlets t
JOIN daily_sales ds
  ON ds.tenant_id = t.tenant_id
 AND ds.outlet_id = t.outlet_id
WHERE ds.tenant_id = :tenant_id{where_date}
GROUP BY t.outlet_code, t.outlet_name, t.entity_total_net_sales, ds.channel
ORDER BY t.entity_total_net_sales DESC, t.outlet_name ASC, channel_net_sales DESC, ds.channel ASC"""
        return {
            "interpreted_intent": f"Top {qa['limit']} outlets ranked by total net_sales with channel breakdown.",
            "sql_query": sql,
            "parameters": params,
            "used_tables": ["daily_sales", "outlets"],
            "used_columns": {
                "outlets": ["tenant_id", "id", "outlet_code", "outlet_name"],
                "daily_sales": used_fact_cols,
            },
            "explanation": "Identifies top outlets by overall net sales in a CTE before breaking down by channel and sorting entities descending with nested channel revenue descending.",
            "assumptions": list(spec["assumptions"]),
        }

    group_by = ", ".join(group_dims)
    limit_clause = ""
    if qa.get("limit"):
        params["row_limit"] = int(qa["limit"])
        limit_clause = "\nLIMIT :row_limit"

    metric_block = ",\n    ".join(metric_exprs)
    sql = f"""SELECT
    o.outlet_code,
    o.outlet_name,{select_extra}
    {metric_block}
FROM {fact_tbl} {alias}
JOIN outlets o
  ON o.tenant_id = {alias}.tenant_id
 AND o.id = {alias}.outlet_id
WHERE {alias}.tenant_id = :tenant_id{where_date}
GROUP BY {group_by}
ORDER BY {group_by}{limit_clause}"""

    return {
        "interpreted_intent": intent,
        "sql_query": sql,
        "parameters": params,
        "used_tables": sorted({"outlets", fact_tbl}),
        "used_columns": {
            "outlets": ["tenant_id", "id", "outlet_code", "outlet_name"],
            fact_tbl: used_fact_cols,
        },
        "explanation": spec["explanation"],
        "assumptions": list(spec["assumptions"]),
    }


def _simulate_sql_draft(envelope: dict[str, Any]) -> dict[str, Any]:
    qa = envelope.get("question_analysis") or envelope.get("qa") or {}
    tables = _extract_table_names(envelope)
    cols_by_table = envelope.get("relevant_columns") or envelope.get("columns") or {}
    grain = envelope.get("aggregation_grain") or envelope.get("grain") or ""

    if grain == "independent_cte_per_fact" and "outlets" in tables:
        return _build_multi_fact_outlet_sql(envelope, qa, cols_by_table)
    if "bank_statement_transactions" in tables:
        return _build_bank_summary_sql(envelope, qa, cols_by_table)
    if "vendor_payable_snapshots" in tables:
        return _build_vendor_snapshot_sql(envelope, qa)
    if "aggregator_payouts" in tables:
        return _build_aggregator_sql(envelope, qa)
    if "catering_invoices" in tables and "daily_sales" not in tables:
        return _build_catering_invoices_sql(envelope, qa)
    return _build_grouped_fact_outlet_sql(envelope, qa, cols_by_table)


class MockLLMProvider(LLMProvider):
    """Deterministic schema-prompt-driven mock provider for offline Stage 2 testing."""

    def __init__(
        self,
        config: ModelConfig | None = None,
        *,
        scripted_responses: Sequence[LLMResponse | Exception] | None = None,
        responder: MockResponder | None = None,
    ) -> None:
        super().__init__(config or ModelConfig(provider_name="mock", model_name="mock-analytics-v1"))
        self._queue: list[LLMResponse | Exception] = list(scripted_responses or [])
        self._responder = responder
        self.call_history: list[MockCallRecord] = []

    @property
    def provider_name(self) -> str:
        return "mock"

    def _next_token_usage(self, messages: Sequence[LLMMessage], output_text: str) -> TokenUsage:
        prompt_tokens = sum(max(1, len(m.content) // 4) for m in messages)
        completion_tokens = max(1, len(output_text) // 4)
        return TokenUsage(
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            total_tokens=prompt_tokens + completion_tokens,
        )

    def generate(
        self,
        messages: Sequence[LLMMessage],
        *,
        model_config: ModelConfig | None = None,
        response_schema: type[BaseModel] | None = None,
    ) -> LLMResponse:
        active_cfg = model_config or self._config
        call_idx = len(self.call_history) + 1
        user_content = next((m.content for m in reversed(messages) if m.role == "user"), "")

        task_type = "generic"
        if '"task": "context_analysis"' in user_content or '"task":"context_analysis"' in user_content:
            task_type = "context_analysis"
        elif '"task": "sql_generation"' in user_content or '"task":"sql_generation"' in user_content:
            task_type = "sql_generation"

        if self._queue:
            queued = self._queue.pop(0)
            if isinstance(queued, Exception):
                raise queued
            self.call_history.append(
                MockCallRecord(
                    call_index=call_idx,
                    task_type=task_type,
                    response_schema_name=response_schema.__name__ if response_schema else None,
                    messages=tuple(messages),
                    model_config=active_cfg,
                    usage=queued.usage,
                )
            )
            return queued

        if self._responder is not None:
            result = self._responder(messages, response_schema)
            if isinstance(result, Exception):
                raise result
            self.call_history.append(
                MockCallRecord(
                    call_index=call_idx,
                    task_type=task_type,
                    response_schema_name=response_schema.__name__ if response_schema else None,
                    messages=tuple(messages),
                    model_config=active_cfg,
                    usage=result.usage,
                )
            )
            return result

        envelope = _extract_json_envelope(user_content)
        task_type = str(envelope.get("task", task_type))
        if task_type == "context_analysis":
            payload = _simulate_context_decision(envelope, user_content)
        elif task_type == "sql_generation":
            payload = _simulate_sql_draft(envelope)
        else:
            raise ValueError(f"Unsupported mock task: {task_type!r}")

        serialized = json.dumps(payload, indent=2)
        usage = self._next_token_usage(messages, serialized)
        resp = LLMResponse(
            content=serialized,
            parsed=payload,
            model_name=active_cfg.model_name,
            provider_name=self.provider_name,
            usage=usage,
            raw_metadata={"simulated": True, "task_type": task_type},
        )
        self.call_history.append(
            MockCallRecord(
                call_index=call_idx,
                task_type=task_type,
                response_schema_name=response_schema.__name__ if response_schema else None,
                messages=tuple(messages),
                model_config=active_cfg,
                usage=usage,
            )
        )
        return resp
