"""Master-data reference resolution and unresolved/review-flag reporting."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .normalizer import normalize_outlet_label


@dataclass
class ReferenceRegistry:
    """In-memory lookup index built from master sheets (Outlets, Vendors, Bank accounts)."""

    outlets_by_code: dict[str, dict[str, Any]] = field(default_factory=dict)
    outlets_by_name: dict[str, dict[str, Any]] = field(default_factory=dict)
    outlets_by_swiggy_id: dict[str, dict[str, Any]] = field(default_factory=dict)
    outlets_by_zomato_id: dict[str, dict[str, Any]] = field(default_factory=dict)
    vendors_by_code: dict[str, dict[str, Any]] = field(default_factory=dict)
    vendors_by_gstin: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    vendors_by_name: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    bank_accounts_by_name: dict[str, dict[str, Any]] = field(default_factory=dict)
    payment_channels_by_name: dict[str, dict[str, Any]] = field(default_factory=dict)
    cash_accounts_by_name: dict[str, dict[str, Any]] = field(default_factory=dict)


@dataclass
class ResolutionReport:
    """Summary of reference resolution, ambiguity, and soft audit flags."""

    unresolved_references: list[dict[str, Any]] = field(default_factory=list)
    review_flags: list[dict[str, Any]] = field(default_factory=list)
    resolved_counts: dict[str, int] = field(default_factory=dict)


def build_reference_registry(
    normalized_sheets: dict[str, list[dict[str, Any]]],
) -> ReferenceRegistry:
    """Index master rows by stable identifiers and canonical names."""
    reg = ReferenceRegistry()

    for row in normalized_sheets.get("Outlets", []):
        code = (row.get("outlet_code") or "").strip().upper()
        name = row.get("outlet") or ""
        canonical_name, _ = normalize_outlet_label(name)
        if code:
            reg.outlets_by_code[code] = row
        if canonical_name:
            reg.outlets_by_name[canonical_name.lower()] = row
        if row.get("swiggy_restaurant_id"):
            reg.outlets_by_swiggy_id[str(row["swiggy_restaurant_id"])] = row
        if row.get("zomato_restaurant_id"):
            reg.outlets_by_zomato_id[str(row["zomato_restaurant_id"])] = row

    for row in normalized_sheets.get("Vendors", []):
        vcode = (row.get("vendor_id") or "").strip().upper()
        if vcode:
            reg.vendors_by_code[vcode] = row
        if row.get("gstin"):
            reg.vendors_by_gstin.setdefault(row["gstin"].strip().upper(), []).append(row)
        if row.get("vendor_name"):
            reg.vendors_by_name.setdefault(
                " ".join(row["vendor_name"].strip().lower().split()), []
            ).append(row)

    for row in normalized_sheets.get("Bank accounts", []):
        acct_type = (row.get("type") or "").strip()
        acct_name = row.get("account") or ""
        if acct_type == "Current account":
            reg.bank_accounts_by_name[acct_name] = row
        elif acct_type in {"Payment gateway", "Card acquiring"}:
            reg.payment_channels_by_name[acct_name] = row
        elif acct_type == "Cash in hand":
            reg.cash_accounts_by_name[acct_name] = row

    return reg


def _resolve_outlet_row(
    reg: ReferenceRegistry,
    *,
    outlet_code: str | None = None,
    outlet_name: str | None = None,
) -> tuple[dict[str, Any] | None, str | None]:
    """Resolve outlet strictly by code and/or canonical name without fuzzy guessing."""
    by_code = reg.outlets_by_code.get(outlet_code.strip().upper()) if outlet_code else None
    by_name = (
        reg.outlets_by_name.get(outlet_name.strip().lower()) if outlet_name else None
    )
    if by_name is None and outlet_name:
        by_name = reg.outlets_by_code.get(outlet_name.strip().upper())

    if outlet_code and outlet_name:
        if not by_code or not by_name:
            return None, (
                f"Unresolved outlet pairing (code={outlet_code!r}, name={outlet_name!r})"
            )
        if by_code is not by_name:
            return None, (
                f"Conflicting outlet_code={outlet_code!r} and outlet={outlet_name!r}"
            )
        return by_code, None
    if outlet_code:
        if by_code:
            return by_code, None
        return None, f"Unknown outlet_code={outlet_code!r}"
    if outlet_name:
        if by_name:
            return by_name, None
        return None, f"Unknown outlet={outlet_name!r}"
    return None, "Missing both outlet_code and outlet_name"


def _resolve_vendor_row(
    reg: ReferenceRegistry,
    *,
    vendor_code: str | None = None,
    vendor_gstin: str | None = None,
    vendor_name: str | None = None,
) -> tuple[dict[str, Any] | None, str | None]:
    """Resolve vendor via stable code, then GSTIN, then unambiguous exact name."""
    if vendor_code:
        v = reg.vendors_by_code.get(vendor_code.strip().upper())
        if v:
            return v, None
        return None, f"Unknown vendor_id={vendor_code!r}"

    if vendor_gstin:
        matches = reg.vendors_by_gstin.get(vendor_gstin.strip().upper(), [])
        if len(matches) == 1:
            return matches[0], None
        if len(matches) > 1:
            return None, f"Ambiguous vendor GSTIN={vendor_gstin!r} ({len(matches)} matches)"

    if vendor_name:
        key = " ".join(vendor_name.strip().lower().split())
        matches = reg.vendors_by_name.get(key, [])
        if len(matches) == 1:
            return matches[0], None
        if len(matches) > 1:
            return None, f"Ambiguous vendor_name={vendor_name!r} ({len(matches)} matches)"

    return None, f"Unresolved vendor (id={vendor_code!r}, name={vendor_name!r})"


def resolve_all_references(
    normalized_sheets: dict[str, list[dict[str, Any]]],
    reg: ReferenceRegistry,
) -> ResolutionReport:
    """Resolve foreign-key references for every operational sheet and flag ambiguities."""
    report = ResolutionReport()

    def _record_unresolved(sheet: str, row: dict[str, Any], reason: str) -> None:
        row.setdefault("_resolution_errors", []).append(reason)
        report.unresolved_references.append(
            {
                "sheet": sheet,
                "source_row": row["_source_row"],
                "reason": reason,
            }
        )

    def _record_flag(sheet: str, row: dict[str, Any], code: str, detail: str) -> None:
        row.setdefault("_review_flags", []).append({"code": code, "detail": detail})
        report.review_flags.append(
            {
                "sheet": sheet,
                "source_row": row["_source_row"],
                "code": code,
                "detail": detail,
            }
        )

    # 1. Daily sales -> Outlets
    for row in normalized_sheets.get("Daily sales", []):
        outlet, err = _resolve_outlet_row(
            reg,
            outlet_code=row.get("outlet_code"),
            outlet_name=row.get("_canonical_outlet_name"),
        )
        if err or not outlet:
            _record_unresolved("Daily sales", row, err or "Unresolved outlet")
        else:
            row["_resolved_outlet_code"] = outlet["outlet_code"]
            report.resolved_counts["Daily sales.outlet"] = (
                report.resolved_counts.get("Daily sales.outlet", 0) + 1
            )

    # 2. Catering invoices -> Outlets
    for row in normalized_sheets.get("Catering invoices", []):
        outlet, err = _resolve_outlet_row(
            reg, outlet_name=row.get("_canonical_outlet_name")
        )
        if err or not outlet:
            _record_unresolved("Catering invoices", row, err or "Unresolved outlet")
        else:
            row["_resolved_outlet_code"] = outlet["outlet_code"]
            report.resolved_counts["Catering invoices.outlet"] = (
                report.resolved_counts.get("Catering invoices.outlet", 0) + 1
            )

    # 3. Aggregator payouts -> Outlets (by Swiggy/Zomato restaurant_id)
    for row in normalized_sheets.get("Aggregator payouts", []):
        agg = (row.get("aggregator") or "").strip().lower()
        rest_id = row.get("restaurant_id")
        outlet = None
        if agg == "swiggy" and rest_id:
            outlet = reg.outlets_by_swiggy_id.get(rest_id)
        elif agg == "zomato" and rest_id:
            outlet = reg.outlets_by_zomato_id.get(rest_id)
        if not outlet:
            _record_unresolved(
                "Aggregator payouts",
                row,
                f"Unknown {row.get('aggregator')!r} restaurant_id={rest_id!r}",
            )
        else:
            row["_resolved_outlet_code"] = outlet["outlet_code"]
            report.resolved_counts["Aggregator payouts.outlet"] = (
                report.resolved_counts.get("Aggregator payouts.outlet", 0) + 1
            )
            if row.get("status") in {"Short received", "Not received"}:
                _record_flag(
                    "Aggregator payouts",
                    row,
                    "AGGREGATOR_RECONCILIATION_ISSUE",
                    f"settlement_id={row.get('settlement_id')} status={row.get('status')} diff={row.get('difference')}",
                )

    # 4. Purchase invoices -> Vendors + Outlets (with single CK consolidation)
    for row in normalized_sheets.get("Purchase invoices", []):
        vendor, verr = _resolve_vendor_row(
            reg,
            vendor_code=row.get("vendor_id"),
            vendor_gstin=row.get("vendor_gstin"),
            vendor_name=row.get("vendor_name_as_on_bill"),
        )
        if verr or not vendor:
            _record_unresolved("Purchase invoices", row, verr or "Unresolved vendor")
        else:
            row["_resolved_vendor_code"] = vendor["vendor_id"]
            report.resolved_counts["Purchase invoices.vendor"] = (
                report.resolved_counts.get("Purchase invoices.vendor", 0) + 1
            )
            bill_name = (row.get("vendor_name_as_on_bill") or "").strip().lower()
            master_name = (vendor.get("vendor_name") or "").strip().lower()
            if bill_name and master_name and bill_name != master_name:
                _record_flag(
                    "Purchase invoices",
                    row,
                    "VENDOR_BILL_NAME_VARIATION",
                    f"vendor_id={vendor['vendor_id']} bill_name={row.get('vendor_name_as_on_bill')!r} != master={vendor.get('vendor_name')!r}",
                )

        outlet, oerr = _resolve_outlet_row(
            reg,
            outlet_code=row.get("_canonical_outlet_code"),
            outlet_name=row.get("_canonical_outlet_name"),
        )
        if oerr or not outlet:
            _record_unresolved("Purchase invoices", row, oerr or "Unresolved bill_to")
        else:
            row["_resolved_outlet_code"] = outlet["outlet_code"]
            report.resolved_counts["Purchase invoices.outlet"] = (
                report.resolved_counts.get("Purchase invoices.outlet", 0) + 1
            )

        if row.get("payment_status") in {"Paid", "Part paid"} and not row.get("payment_ref"):
            _record_flag(
                "Purchase invoices",
                row,
                "MISSING_PAYMENT_REF",
                f"invoice={row.get('vendor_invoice_no')} status={row.get('payment_status')} has NULL payment_ref",
            )

    # 5. Vendor payables -> Vendors
    for row in normalized_sheets.get("Vendor payables", []):
        vendor, verr = _resolve_vendor_row(
            reg,
            vendor_code=row.get("vendor_id"),
            vendor_name=row.get("vendor_name"),
        )
        if verr or not vendor:
            _record_unresolved("Vendor payables", row, verr or "Unresolved vendor")
        else:
            row["_resolved_vendor_code"] = vendor["vendor_id"]
            report.resolved_counts["Vendor payables.vendor"] = (
                report.resolved_counts.get("Vendor payables.vendor", 0) + 1
            )

    # 6. Petty cash -> Outlets + optional CashHandlingAccount
    default_cash_acct = next(iter(reg.cash_accounts_by_name.keys()), None)
    for row in normalized_sheets.get("Petty cash", []):
        outlet, oerr = _resolve_outlet_row(
            reg,
            outlet_code=row.get("outlet_code"),
            outlet_name=row.get("_canonical_outlet_name"),
        )
        if oerr or not outlet:
            _record_unresolved("Petty cash", row, oerr or "Unresolved outlet")
        else:
            row["_resolved_outlet_code"] = outlet["outlet_code"]
            row["_resolved_cash_account_name"] = default_cash_acct
            report.resolved_counts["Petty cash.outlet"] = (
                report.resolved_counts.get("Petty cash.outlet", 0) + 1
            )

    # 7. Cash-UPI variance -> Outlets + CashHandlingAccount + PaymentChannel
    default_upi_channel = (
        "UPI / QR collections"
        if "UPI / QR collections" in reg.payment_channels_by_name
        else None
    )
    for row in normalized_sheets.get("Cash-UPI variance", []):
        outlet, oerr = _resolve_outlet_row(
            reg, outlet_name=row.get("_canonical_outlet_name")
        )
        if oerr or not outlet:
            _record_unresolved("Cash-UPI variance", row, oerr or "Unresolved outlet")
        else:
            row["_resolved_outlet_code"] = outlet["outlet_code"]
            row["_resolved_cash_account_name"] = default_cash_acct
            row["_resolved_payment_channel_name"] = default_upi_channel
            report.resolved_counts["Cash-UPI variance.outlet"] = (
                report.resolved_counts.get("Cash-UPI variance.outlet", 0) + 1
            )

    # 8. Bank statement -> Actual BankAccount ("Main operating account") + soft ref matching
    default_bank_acct = (
        "Main operating account"
        if "Main operating account" in reg.bank_accounts_by_name
        else next(iter(reg.bank_accounts_by_name.keys()), None)
    )
    known_utrs = {
        r.get("utr") for r in normalized_sheets.get("Aggregator payouts", []) if r.get("utr")
    }
    known_pi_refs = {
        r.get("payment_ref")
        for r in normalized_sheets.get("Purchase invoices", [])
        if r.get("payment_ref")
    }

    for row in normalized_sheets.get("Bank statement", []):
        if not default_bank_acct:
            _record_unresolved(
                "Bank statement", row, "No Current account found in Bank accounts"
            )
            continue
        row["_resolved_bank_account_name"] = default_bank_acct
        report.resolved_counts["Bank statement.bank_account"] = (
            report.resolved_counts.get("Bank statement.bank_account", 0) + 1
        )
        narration = row.get("narration") or ""
        ref_no = row.get("ref_no")
        if narration.strip().upper() == "OPENING BALANCE":
            continue
        matched_known = (
            (ref_no in known_pi_refs)
            or any(u in narration for u in known_utrs)
            or narration.startswith(
                (
                    "MERCHANT SETTL",
                    "UPI SETTLEMENT",
                    "CASH DEP",
                    "NEFT CR-",
                    "BULK SALARY",
                    "RENT ",
                    "SI-RENT-",
                    "BILLPAY-BESCOM-",
                    "BESCOM",
                    "GST ",
                )
            )
        )
        if not matched_known:
            _record_flag(
                "Bank statement",
                row,
                "UNMATCHED_BANK_TXN",
                f"ref_no={ref_no!r} narration={narration!r} requires review",
            )

    return report
