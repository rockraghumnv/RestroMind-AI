"""Row-level schema, nullability, arithmetic, and duplicate validation."""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from .mapping import INGESTION_SHEET_ORDER, SHEET_SPECS

TOLERANCE = Decimal("0.05")


@dataclass
class RejectedRow:
    """Quarantined record that failed required, type, FK, or duplicate checks."""

    sheet_name: str
    source_row: int
    errors: list[str]
    raw_data: dict[str, Any]


@dataclass
class SheetValidationSummary:
    """Per-worksheet validation counts and missing-value breakdown."""

    sheet_name: str
    total_rows: int = 0
    accepted_rows: int = 0
    rejected_rows: int = 0
    skipped_rows: int = 0
    flagged_for_review_rows: int = 0
    null_counts_by_column: dict[str, int] = field(default_factory=dict)


@dataclass
class ValidationResult:
    """Combined validation outcome across all operational sheets."""

    accepted_by_sheet: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    rejected: list[RejectedRow] = field(default_factory=list)
    summaries: dict[str, SheetValidationSummary] = field(default_factory=dict)
    duplicate_keys: list[dict[str, Any]] = field(default_factory=list)

    @property
    def total_accepted(self) -> int:
        return sum(s.accepted_rows for s in self.summaries.values())

    @property
    def total_rejected(self) -> int:
        return sum(s.rejected_rows for s in self.summaries.values())

    @property
    def total_skipped(self) -> int:
        return sum(s.skipped_rows for s in self.summaries.values())

    @property
    def total_flagged_for_review(self) -> int:
        return sum(s.flagged_for_review_rows for s in self.summaries.values())


def _business_key(sheet_name: str, row: dict[str, Any]) -> tuple[Any, ...] | None:
    if sheet_name == "Outlets":
        return (row.get("outlet_code"),)
    if sheet_name == "Vendors":
        return (row.get("vendor_id"),)
    if sheet_name == "Bank accounts":
        return (row.get("account"),)
    if sheet_name == "Daily sales":
        return (row.get("_resolved_outlet_code"), row.get("date"), row.get("channel"))
    if sheet_name == "Catering invoices":
        return (row.get("invoice_no"),)
    if sheet_name == "Aggregator payouts":
        return (row.get("settlement_id"),)
    if sheet_name == "Purchase invoices":
        return (row.get("_resolved_vendor_code"), row.get("vendor_invoice_no"))
    if sheet_name == "Vendor payables":
        return (row.get("_resolved_vendor_code"), row.get("as_of_date"))
    if sheet_name == "Cash-UPI variance":
        return (row.get("_resolved_outlet_code"), row.get("date"))
    if sheet_name == "Bank statement":
        ref_no = row.get("ref_no")
        return (row.get("_resolved_bank_account_name"), ref_no) if ref_no else None
    return None


def _check_arithmetic_rules(
    sheet_name: str, row: dict[str, Any], prev_bank_balance: Decimal | None
) -> list[str]:
    """Verify row-level financial formulas within 0.05 rounding tolerance."""
    warnings: list[str] = []

    if sheet_name == "Daily sales":
        gross = row["gross_sales"]
        disc = row["discounts"]
        loy = row["loyalty_redeemed"]
        net = row["net_sales"]
        gst = row["gst_at_5_percent"]
        total = row["total_billed"]
        paid_sum = (
            row["cash"]
            + row["upi"]
            + row["card"]
            + row["collected_by_aggregator_on_credit"]
        )
        if abs((gross - disc - loy) - net) > TOLERANCE:
            warnings.append("gross - discounts - loyalty != net_sales")
        if abs((net + gst) - total) > TOLERANCE:
            warnings.append("net_sales + gst != total_billed")
        if abs(paid_sum - total) > TOLERANCE:
            warnings.append("payment split != total_billed")

    elif sheet_name == "Catering invoices":
        gross = row["gross"]
        if abs((Decimal(row["pax"]) * row["rate_per_plate"]) - gross) > TOLERANCE:
            warnings.append("pax * rate_per_plate != gross")
        if abs((gross - row["discount"]) - row["net"]) > TOLERANCE:
            warnings.append("gross - discount != net")
        if abs((row["net"] + row["gst_at_5_percent"]) - row["invoice_total"]) > TOLERANCE:
            warnings.append("net + gst != invoice_total")
        if abs((row["invoice_total"] - row["amount_received"]) - row["balance"]) > TOLERANCE:
            warnings.append("invoice_total - amount_received != balance")

    elif sheet_name == "Aggregator payouts":
        expected = (
            row["net_order_value"]
            - row["commission"]
            - row["gst_on_commission_18_percent"]
            - row["penalties"]
            - row["ads_promotions"]
            - row["tds_194_o"]
        )
        if abs(expected - row["payout_expected"]) > TOLERANCE:
            warnings.append("net_order_value - deductions != payout_expected")
        if row.get("amount_received") is not None and row.get("difference") is not None:
            if abs((row["amount_received"] - row["payout_expected"]) - row["difference"]) > TOLERANCE:
                warnings.append("amount_received - payout_expected != difference")

    elif sheet_name == "Purchase invoices":
        tax_sum = row["taxable_value"] + row["cgst"] + row["sgst"] + row["igst"]
        if abs(tax_sum - row["invoice_total"]) > TOLERANCE:
            warnings.append("taxable + cgst + sgst + igst != invoice_total")
        if abs((row["invoice_total"] - row["amount_paid"]) - row["balance_due"]) > TOLERANCE:
            warnings.append("invoice_total - amount_paid != balance_due")

    elif sheet_name == "Vendor payables":
        if abs((row["invoiced"] - row["paid"]) - row["outstanding"]) > TOLERANCE:
            warnings.append("invoiced - paid != outstanding")
        bucket_sum = (
            row["not_yet_due"]
            + row["overdue_1_30_days"]
            + row["overdue_31_60_days"]
            + row["overdue_61_90_days"]
            + row["overdue_90_days"]
        )
        if abs(bucket_sum - row["outstanding"]) > TOLERANCE:
            warnings.append("aging buckets sum != outstanding")

    elif sheet_name == "Cash-UPI variance":
        if abs((row["cash_counted_at_closing"] - row["cash_as_per_pos"]) - row["cash_difference"]) > TOLERANCE:
            warnings.append("cash_counted - cash_pos != cash_difference")
        if abs((row["upi_as_per_payment_app_report"] - row["upi_as_per_pos"]) - row["upi_difference"]) > TOLERANCE:
            warnings.append("upi_app - upi_pos != upi_difference")
        if abs((row["cash_difference"] + row["upi_difference"]) - row["net_difference"]) > TOLERANCE:
            warnings.append("cash_diff + upi_diff != net_difference")

    elif sheet_name == "Bank statement" and prev_bank_balance is not None:
        dr = row.get("withdrawal_dr") or Decimal("0.00")
        cr = row.get("deposit_cr") or Decimal("0.00")
        if abs((prev_bank_balance + cr - dr) - row["balance"]) > TOLERANCE:
            warnings.append("running balance discontinuity")

    return warnings


def validate_normalized_sheets(
    normalized_sheets: dict[str, list[dict[str, Any]]],
) -> ValidationResult:
    """Validate all normalized operational sheets without mutating source amounts."""
    result = ValidationResult()

    for sheet_name in INGESTION_SHEET_ORDER:
        spec = SHEET_SPECS[sheet_name]
        rows = normalized_sheets.get(sheet_name, [])
        summary = SheetValidationSummary(sheet_name=sheet_name, total_rows=len(rows))
        accepted_rows: list[dict[str, Any]] = []
        seen_keys: set[tuple[Any, ...]] = set()
        prev_bank_balance: Decimal | None = None

        for row in rows:
            for col in (*spec.required_columns, *spec.optional_columns):
                if row.get(col) is None:
                    summary.null_counts_by_column[col] = (
                        summary.null_counts_by_column.get(col, 0) + 1
                    )

            errors: list[str] = []
            errors.extend(row.get("_parse_errors", []))
            errors.extend(row.get("_resolution_errors", []))

            for req_col in spec.required_columns:
                if row.get(req_col) is None:
                    errors.append(f"Missing required field '{req_col}'")

            if sheet_name == "Outlets" and row.get("seats") is not None and row["seats"] < 0:
                errors.append("seats must be >= 0")
            if sheet_name == "Daily sales" and row.get("orders") is not None and row["orders"] < 0:
                errors.append("orders must be >= 0")
            if sheet_name == "Catering invoices":
                if row.get("pax") is not None and row["pax"] <= 0:
                    errors.append("pax must be > 0")
                if row.get("credit_days") is not None and row["credit_days"] < 0:
                    errors.append("credit_days must be >= 0")
            if sheet_name == "Aggregator payouts" and row.get("orders") is not None and row["orders"] < 0:
                errors.append("orders must be >= 0")
            if sheet_name == "Vendors" and row.get("credit_days") is not None and row["credit_days"] < 0:
                errors.append("credit_days must be >= 0")
            if sheet_name == "Petty cash" and row.get("amount") is not None and row["amount"] < 0:
                errors.append("amount must be >= 0")
            if sheet_name == "Bank statement":
                if row.get("withdrawal_dr") is not None and row.get("deposit_cr") is not None:
                    errors.append("withdrawal_dr and deposit_cr cannot both be non-null")

            if not errors:
                bkey = _business_key(sheet_name, row)
                if bkey is not None:
                    if bkey in seen_keys:
                        errors.append(f"Duplicate business key {bkey!r}")
                        result.duplicate_keys.append(
                            {
                                "sheet": sheet_name,
                                "source_row": row["_source_row"],
                                "key": [str(x) for x in bkey],
                            }
                        )
                    else:
                        seen_keys.add(bkey)

            if errors:
                summary.rejected_rows += 1
                result.rejected.append(
                    RejectedRow(
                        sheet_name=sheet_name,
                        source_row=row["_source_row"],
                        errors=errors,
                        raw_data=row["_raw_snapshot"],
                    )
                )
                continue

            # Check arithmetic tie-outs (flag discrepancies for review without modifying data).
            arith_warnings = _check_arithmetic_rules(sheet_name, row, prev_bank_balance)
            for warn in arith_warnings:
                row.setdefault("_review_flags", []).append(
                    {"code": "ARITHMETIC_VARIANCE", "detail": warn}
                )
            if sheet_name == "Bank statement":
                prev_bank_balance = row["balance"]

            if row.get("_review_flags"):
                summary.flagged_for_review_rows += 1

            summary.accepted_rows += 1
            accepted_rows.append(row)

        result.accepted_by_sheet[sheet_name] = accepted_rows
        result.summaries[sheet_name] = summary

    return result
