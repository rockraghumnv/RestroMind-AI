"""Deterministic natural-language question analyzer for Stage 2 SQL generation."""

from __future__ import annotations

import calendar
import re
from datetime import date, timedelta

from .exceptions import QuestionAnalysisError
from .models import DateRangeSpec, QuestionAnalysis

_MONTH_NUMBERS: dict[str, int] = {
    "jan": 1,
    "january": 1,
    "feb": 2,
    "february": 2,
    "mar": 3,
    "march": 3,
    "apr": 4,
    "april": 4,
    "may": 5,
    "jun": 6,
    "june": 6,
    "jul": 7,
    "july": 7,
    "aug": 8,
    "august": 8,
    "sep": 9,
    "sept": 9,
    "september": 9,
    "oct": 10,
    "october": 10,
    "nov": 11,
    "november": 11,
    "dec": 12,
    "december": 12,
}

_MONTH_PATTERN = "|".join(sorted(_MONTH_NUMBERS, key=len, reverse=True))

_METRIC_PATTERNS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("net_sales", ("net sales", "net revenue", "sales")),
    ("gross_sales", ("gross sales",)),
    ("purchase_total", ("purchases", "purchase amount", "purchase total", "spend")),
    ("petty_cash_amount", ("petty cash", "cash expenses", "petty cash expenses")),
    ("payout_shortfall", ("short receipts", "short received", "shortfall", "difference")),
    ("pending_payouts", ("pending", "not received", "unsettled")),
    ("vendor_outstanding", ("owe vendors", "owed", "outstanding", "payable", "payables")),
    ("vendor_overdue", ("overdue", "aging", "past due")),
    ("catering_unpaid_balance", ("unpaid catering", "catering balances", "unpaid balance", "receivables")),
    ("catering_revenue", ("catering revenue", "catering sales")),
    ("bank_closing_balance", ("closing balance", "bank balance", "ending balance")),
    ("bank_inflows", ("inflows", "deposits", "credits", "deposit_cr")),
    ("bank_outflows", ("outflows", "withdrawals", "debits", "withdrawal_dr")),
    ("cash_upi_variance", ("variance", "shortage", "excess", "cash-upi")),
)

_DIMENSION_PATTERNS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("outlet", ("outlet", "outlets", "outlet-wise", "branch", "store", "location")),
    ("channel", ("channel", "channels", "platform")),
    ("aggregator", ("swiggy", "zomato", "aggregator")),
    ("vendor", ("vendor", "vendors", "supplier", "suppliers")),
    ("invoice", ("invoice", "invoices", "bill", "bills")),
    ("bank_account", ("bank account", "bank accounts", "bank")),
    ("month", ("monthly", "by month", "month")),
    ("day", ("daily", "by day", "per day")),
)

_FILTER_KEYWORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("aggregator:swiggy", ("swiggy",)),
    ("aggregator:zomato", ("zomato",)),
    ("status:unpaid", ("unpaid",)),
    ("status:short_received", ("short receipts", "short received")),
    ("status:pending", ("pending",)),
    ("status:overdue", ("overdue",)),
)

_DOMAIN_PATTERNS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("sales", ("sales", "revenue", "turnover", "swiggy", "zomato", "dine-in", "takeaway")),
    ("procurement", ("purchase", "purchases", "vendor", "supplier", "invoice", "bill")),
    ("payables", ("owe", "payable", "payables", "outstanding", "overdue", "aging")),
    ("aggregators", ("payout", "payouts", "short receipts", "swiggy", "zomato", "settlement")),
    ("catering", ("catering", "pax", "event")),
    ("banking", ("bank", "closing balance", "inflows", "outflows", "statement")),
    ("treasury", ("petty cash", "variance", "cashier", "shortage")),
    ("outlets", ("outlet", "outlets", "outlet-wise", "branch")),
)


def _month_end_exclusive(year: int, month: int) -> date:
    last_day = calendar.monthrange(year, month)[1]
    return date(year, month, last_day) + timedelta(days=1)


def _extract_date_range(q_low: str) -> DateRangeSpec | None:
    range_match = re.search(
        rf"\b(?P<m1>{_MONTH_PATTERN})\s*(?:and|to|-|through|&)\s*(?P<m2>{_MONTH_PATTERN})\s+(?P<year>20\d{{2}})\b",
        q_low,
    )
    if range_match:
        m1 = _MONTH_NUMBERS[range_match.group("m1")]
        m2 = _MONTH_NUMBERS[range_match.group("m2")]
        year = int(range_match.group("year"))
        start_month, end_month = (m1, m2) if m1 <= m2 else (m2, m1)
        return DateRangeSpec(
            start_date=date(year, start_month, 1).isoformat(),
            end_date_exclusive=_month_end_exclusive(year, end_month).isoformat(),
            raw_expression=range_match.group(0),
            grain="month_range",
        )

    single_month = re.search(
        rf"\b(?P<m>{_MONTH_PATTERN})\s+(?P<year>20\d{{2}})\b",
        q_low,
    )
    if single_month:
        m = _MONTH_NUMBERS[single_month.group("m")]
        year = int(single_month.group("year"))
        return DateRangeSpec(
            start_date=date(year, m, 1).isoformat(),
            end_date_exclusive=_month_end_exclusive(year, m).isoformat(),
            raw_expression=single_month.group(0),
            grain="month",
        )

    iso_dates = re.findall(r"\b(20\d{2}-\d{2}-\d{2})\b", q_low)
    if len(iso_dates) >= 2:
        d1, d2 = sorted(iso_dates[:2])
        end_excl = (date.fromisoformat(d2) + timedelta(days=1)).isoformat()
        return DateRangeSpec(
            start_date=d1,
            end_date_exclusive=end_excl,
            raw_expression=f"{d1} to {d2}",
            grain="custom_dates",
        )
    if len(iso_dates) == 1:
        d1 = iso_dates[0]
        end_excl = (date.fromisoformat(d1) + timedelta(days=1)).isoformat()
        return DateRangeSpec(
            start_date=d1,
            end_date_exclusive=end_excl,
            raw_expression=d1,
            grain="day",
        )

    if re.search(r"\blast\s+month\b", q_low):
        today = date.today()
        prev_month_last = today.replace(day=1) - timedelta(days=1)
        prev_month_first = prev_month_last.replace(day=1)
        return DateRangeSpec(
            start_date=prev_month_first.isoformat(),
            end_date_exclusive=(prev_month_last + timedelta(days=1)).isoformat(),
            raw_expression="last month",
            grain="month",
        )

    for rel in ("right now", "as of now", "currently", "today", "latest"):
        if re.search(rf"\b{re.escape(rel)}\b", q_low):
            return DateRangeSpec(
                start_date=None,
                end_date_exclusive=None,
                raw_expression=rel,
                grain="latest_snapshot",
            )

    return None


def _match_labels(q_low: str, table: tuple[tuple[str, tuple[str, ...]], ...]) -> list[str]:
    found: list[str] = []
    for label, phrases in table:
        for phrase in phrases:
            if re.search(rf"\b{re.escape(phrase)}\b", q_low):
                found.append(label)
                break
    return found


def _extract_sorting_and_limit(q_low: str) -> tuple[list[str], int | None]:
    sorting: list[str] = []
    limit: int | None = None

    top_match = re.search(r"\btop\s+(\d+)\b", q_low)
    if top_match:
        limit = int(top_match.group(1))
        sorting.append("metric_desc")
    elif any(w in q_low for w in ("highest", "largest", "most", "top")):
        sorting.append("metric_desc")
    elif any(w in q_low for w in ("lowest", "smallest", "least")):
        sorting.append("metric_asc")

    if "compare" in q_low or "by outlet" in q_low or "across outlets" in q_low or "outlet-wise" in q_low:
        sorting.append("dimension_asc")
    return sorting, limit


def _infer_granularity(dimensions: list[str], q_low: str) -> str:
    if "outlet" in dimensions and "channel" in dimensions:
        return "outlet_channel"
    if "outlet" in dimensions:
        return "outlet"
    if "vendor" in dimensions:
        return "vendor"
    if "invoice" in dimensions or "payout" in q_low:
        return "payout_statement" if "payout" in q_low else "invoice"
    if "bank_account" in dimensions:
        return "bank_account"
    return "summary"


def _infer_intent(q_low: str, metrics: list[str], dimensions: list[str]) -> str:
    if "compare" in q_low:
        return "multi_metric_comparison" if len(metrics) >= 2 else "comparative_aggregation"
    if any(m in metrics for m in ("payout_shortfall", "pending_payouts")):
        return "exception_and_reconciliation"
    if any(m in metrics for m in ("bank_closing_balance", "bank_inflows", "bank_outflows")):
        return "bank_cashflow_and_balance"
    if any(m in metrics for m in ("vendor_outstanding", "vendor_overdue")):
        return "payable_position"
    if "catering_revenue" in metrics and "catering_unpaid_balance" in metrics:
        return "ambiguous_dual_grain_catering"
    if "status:unpaid" in _match_labels(q_low, _FILTER_KEYWORDS) or "which " in q_low:
        return "filtered_detail_listing"
    if dimensions:
        return "grouped_aggregation"
    return "analytical_summary"


class QuestionAnalyzer:
    """Extracts structured business intent and constraints from natural-language questions."""

    def analyze(self, question: str) -> QuestionAnalysis:
        """Analyze a user's question deterministically without inventing domain definitions."""
        cleaned = (question or "").strip()
        if not cleaned:
            raise QuestionAnalysisError("Question must be a non-empty string.")

        q_low = cleaned.lower()
        metrics = _match_labels(q_low, _METRIC_PATTERNS)
        dimensions = _match_labels(q_low, _DIMENSION_PATTERNS)
        filters = _match_labels(q_low, _FILTER_KEYWORDS)
        date_range = _extract_date_range(q_low)
        sorting, limit = _extract_sorting_and_limit(q_low)
        granularity = _infer_granularity(dimensions, q_low)
        domains = _match_labels(q_low, _DOMAIN_PATTERNS)
        intent = _infer_intent(q_low, metrics, dimensions)

        potential_ambiguities: list[str] = []
        missing_info: list[str] = []

        if "catering" in q_low and "revenue" in q_low and any(
            w in q_low for w in ("balance", "unpaid", "invoice", "due")
        ):
            potential_ambiguities.append(
                "Catering revenue (POS net_sales) and catering unpaid balances (B2B invoices) live at different grains."
            )
        if ("right now" in q_low or "currently" in q_low) and "vendor" in q_low:
            missing_info.append(
                "No explicit reference date supplied; 'right now' depends on latest snapshot as_of_date vs bill due_date."
            )
        if date_range is None and intent in {"grouped_aggregation", "comparative_aggregation", "multi_metric_comparison"}:
            missing_info.append("No explicit date filter specified in question.")

        summary_parts = [f"intent={intent}"]
        if metrics:
            summary_parts.append(f"metrics={','.join(metrics)}")
        if dimensions:
            summary_parts.append(f"dimensions={','.join(dimensions)}")
        if date_range and date_range.raw_expression:
            summary_parts.append(f"period={date_range.raw_expression}")

        return QuestionAnalysis(
            original_question=cleaned,
            business_intent=intent,
            summary="; ".join(summary_parts),
            requested_metrics=metrics,
            dimensions=dimensions,
            date_range=date_range,
            filters=filters,
            sorting=sorting,
            limit=limit,
            output_granularity=granularity,
            potential_ambiguities=potential_ambiguities,
            missing_information=missing_info,
            candidate_domains=domains,
        )
