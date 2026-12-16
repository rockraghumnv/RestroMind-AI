"""Controlled data normalization: dates, monetary values, IDs, aliases, and narrations."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any

from .mapping import SHEET_SPECS
from .workbook_reader import SheetData

# Explicit, controlled alias mappings observed in raw/cleaned restaurant workbooks.
OUTLET_NAME_ALIASES: dict[str, str] = {
    "indira nagar": "Indiranagar",
    "indiranagar": "Indiranagar",
    "kormangala": "Koramangala",
    "koramangala": "Koramangala",
    "malleswaram": "Malleshwaram",
    "malleshwaram": "Malleshwaram",
    "hsr layout": "HSR Layout",
    "whitefield": "Whitefield",
    "jayanagar": "Jayanagar",
    "jp nagar": "JP Nagar",
    "electronic city": "Electronic City",
    "central kitchen": "Central Kitchen",
}

# Purchase invoice bill_to destinations that consolidate to the single CK outlet.
BILL_TO_CK_ALIASES: set[str] = {
    "central kitchen - bommasandra",
    "staff canteen (ck)",
    "central kitchen",
    "ck",
}

EXPLICIT_DATE_FORMATS: tuple[str, ...] = (
    "%Y-%m-%d",
    "%d-%m-%Y",
    "%d/%m/%Y",
    "%d-%m-%y",
    "%d/%m/%y",
    "%d %b %Y",
    "%d-%b-%Y",
    "%d %B %Y",
    "%d-%b-%y",
)

NUMERIC_SLASH_OR_DASH_RE = re.compile(r"^(\d{1,2})[-/](\d{1,2})[-/](\d{2,4})$")


@dataclass
class DateParseResult:
    """Result of parsing a single date cell."""

    value: date | None
    status: str  # "null", "native", "parsed_string", "ambiguous", "unparseable"
    raw_value: Any


@dataclass
class NormalizationStats:
    """Audit statistics accumulated during workbook normalization."""

    date_native_count: int = 0
    date_string_parsed_count: int = 0
    date_ambiguous_count: int = 0
    date_unparseable_count: int = 0
    outlet_alias_normalizations: list[dict[str, Any]] = field(default_factory=list)
    truncated_narration_count: int = 0
    truncated_narration_samples: list[dict[str, Any]] = field(default_factory=list)


def is_blank_value(value: Any) -> bool:
    """Return True if value represents missing/empty data (None, NaN, or blank string)."""
    if value is None:
        return True
    if isinstance(value, float) and math.isnan(value):
        return True
    if isinstance(value, str) and not value.strip():
        return True
    return False


def clean_text(value: Any) -> str | None:
    """Trim whitespace and convert blank strings/NaNs to None (preserving non-blank text)."""
    if is_blank_value(value):
        return None
    return str(value).strip()


def normalize_identifier(value: Any) -> str | None:
    """Convert identifier fields to text without losing precision or adding '.0'."""
    if is_blank_value(value):
        return None
    if isinstance(value, int) and not isinstance(value, bool):
        return str(value)
    if isinstance(value, float):
        if value.is_integer():
            return str(int(value))
        return str(value).strip()
    text_val = str(value).strip()
    if text_val.endswith(".0") and text_val[:-2].isdigit():
        return text_val[:-2]
    return text_val


def parse_explicit_date(
    value: Any, *, date_order: str = "DMY"
) -> DateParseResult:
    """Parse date explicitly without guessing ambiguous strings in STRICT mode.

    Args:
        value: Raw cell value.
        date_order: "DMY" (Indian day-first convention verified against cleaned workbook)
            or "STRICT" (quarantines numeric DD/MM/YY strings where both parts <= 12
            and DD != MM).
    """
    if is_blank_value(value):
        return DateParseResult(value=None, status="null", raw_value=value)

    if isinstance(value, datetime):
        return DateParseResult(value=value.date(), status="native", raw_value=value)
    if isinstance(value, date):
        return DateParseResult(value=value, status="native", raw_value=value)

    text_val = str(value).strip()
    match = NUMERIC_SLASH_OR_DASH_RE.match(text_val)
    if match and date_order.upper() == "STRICT":
        part1, part2 = int(match.group(1)), int(match.group(2))
        if part1 <= 12 and part2 <= 12 and part1 != part2:
            return DateParseResult(value=None, status="ambiguous", raw_value=value)

    for fmt in EXPLICIT_DATE_FORMATS:
        try:
            parsed = datetime.strptime(text_val, fmt).date()
            return DateParseResult(value=parsed, status="parsed_string", raw_value=value)
        except ValueError:
            continue

    return DateParseResult(value=None, status="unparseable", raw_value=value)


def parse_decimal(
    value: Any, *, scale: int = 2
) -> tuple[Decimal | None, str | None]:
    """Parse numeric value into quantized Decimal without replacing None with zero."""
    if is_blank_value(value):
        return None, None
    if isinstance(value, bool):
        return None, f"Invalid numeric boolean value: {value!r}"
    try:
        dec = Decimal(str(value).strip())
    except (InvalidOperation, ValueError):
        return None, f"Unparseable numeric value: {value!r}"
    if not dec.is_finite():
        return None, f"Non-finite numeric value: {value!r}"
    quant = Decimal("1") if scale == 0 else Decimal(f"1.{'0' * scale}")
    return dec.quantize(quant, rounding=ROUND_HALF_UP), None


def parse_integer(value: Any) -> tuple[int | None, str | None]:
    """Parse integer value strictly without silently defaulting None to 0."""
    if is_blank_value(value):
        return None, None
    if isinstance(value, bool):
        return None, f"Invalid integer boolean value: {value!r}"
    if isinstance(value, int):
        return value, None
    if isinstance(value, float):
        if value.is_integer():
            return int(value), None
        return None, f"Non-integer float value: {value!r}"
    text_val = str(value).strip()
    if re.fullmatch(r"-?\d+", text_val):
        return int(text_val), None
    try:
        dec = Decimal(text_val)
        if dec == dec.to_integral_value():
            return int(dec), None
    except InvalidOperation:
        pass
    return None, f"Unparseable integer value: {value!r}"


def parse_boolean(value: Any) -> tuple[bool | None, str | None]:
    """Parse Yes/No or True/False boolean flags cleanly."""
    if is_blank_value(value):
        return None, None
    if isinstance(value, bool):
        return value, None
    text_val = str(value).strip().lower()
    if text_val in {"yes", "true", "1", "y"}:
        return True, None
    if text_val in {"no", "false", "0", "n"}:
        return False, None
    return None, f"Unparseable boolean value: {value!r}"


def normalize_outlet_label(raw_label: str | None) -> tuple[str | None, bool]:
    """Normalize known outlet spellings using explicit alias table only."""
    if raw_label is None:
        return None, False
    trimmed = " ".join(raw_label.strip().split())
    key = trimmed.lower()
    if key in OUTLET_NAME_ALIASES:
        canonical = OUTLET_NAME_ALIASES[key]
        return canonical, (canonical != trimmed)
    return trimmed, False


def looks_like_truncated_narration(narration: str) -> bool:
    """Detect common bank narration truncation signatures without altering text."""
    if narration.endswith(("...", "-", "/", " -")):
        return True
    # Bank statements often cut mid-word at fixed ~34/50 chars or end in partial tokens.
    if len(narration) >= 30 and narration.endswith((" PVT", " ENT", " LIM", " C")):
        return True
    return False


def normalize_sheet(
    sheet: SheetData,
    *,
    date_order: str = "DMY",
    stats: NormalizationStats | None = None,
) -> list[dict[str, Any]]:
    """Normalize all rows in a SheetData while preserving raw values and row numbers."""
    spec = SHEET_SPECS[sheet.sheet_name]
    stats = stats or NormalizationStats()
    normalized_rows: list[dict[str, Any]] = []

    for row in sheet.rows:
        norm: dict[str, Any] = {
            "_source_row": row["_source_row"],
            "_sheet_name": sheet.sheet_name,
            "_parse_errors": [],
            "_raw_snapshot": {},
        }

        for col in sheet.headers:
            raw_val = row.get(col)
            norm["_raw_snapshot"][col] = raw_val

            if col == "narration" and sheet.sheet_name == "Bank statement":
                # Preserve bank narration verbatim (only trim None check).
                if is_blank_value(raw_val):
                    norm[col] = None
                else:
                    narr_text = str(raw_val)
                    norm[col] = narr_text
                    if looks_like_truncated_narration(narr_text):
                        stats.truncated_narration_count += 1
                        if len(stats.truncated_narration_samples) < 10:
                            stats.truncated_narration_samples.append(
                                {
                                    "source_row": row["_source_row"],
                                    "ref_no": normalize_identifier(row.get("ref_no")),
                                    "narration": narr_text,
                                }
                            )
                continue

            if col in spec.date_columns:
                res = parse_explicit_date(raw_val, date_order=date_order)
                norm[col] = res.value
                if res.status == "native":
                    stats.date_native_count += 1
                elif res.status == "parsed_string":
                    stats.date_string_parsed_count += 1
                elif res.status == "ambiguous":
                    stats.date_ambiguous_count += 1
                    norm["_parse_errors"].append(
                        f"{col}: ambiguous date format {raw_val!r}"
                    )
                elif res.status == "unparseable":
                    stats.date_unparseable_count += 1
                    norm["_parse_errors"].append(
                        f"{col}: unparseable date {raw_val!r}"
                    )
                continue

            if col in spec.identifier_columns:
                norm[col] = normalize_identifier(raw_val)
                continue

            if col in spec.integer_columns:
                int_val, err = parse_integer(raw_val)
                norm[col] = int_val
                if err:
                    norm["_parse_errors"].append(f"{col}: {err}")
                continue

            if col in spec.numeric_columns:
                scale = 4 if col == "gst_rate" else 2
                dec_val, err = parse_decimal(raw_val, scale=scale)
                norm[col] = dec_val
                if err:
                    norm["_parse_errors"].append(f"{col}: {err}")
                continue

            if col in spec.boolean_columns:
                bool_val, err = parse_boolean(raw_val)
                norm[col] = bool_val
                if err:
                    norm["_parse_errors"].append(f"{col}: {err}")
                continue

            norm[col] = clean_text(raw_val)

        # Preserve raw outlet/bill_to labels and record controlled canonical labels.
        if sheet.sheet_name in {"Daily sales", "Petty cash", "Cash-UPI variance"}:
            raw_outlet = norm.get("outlet")
            canonical_outlet, was_aliased = normalize_outlet_label(raw_outlet)
            norm["_canonical_outlet_name"] = canonical_outlet
            if was_aliased:
                stats.outlet_alias_normalizations.append(
                    {
                        "sheet": sheet.sheet_name,
                        "source_row": norm["_source_row"],
                        "raw": raw_outlet,
                        "normalized": canonical_outlet,
                    }
                )
        elif sheet.sheet_name == "Catering invoices":
            raw_outlet = norm.get("billed_by_outlet")
            canonical_outlet, was_aliased = normalize_outlet_label(raw_outlet)
            norm["_canonical_outlet_name"] = canonical_outlet
            if was_aliased:
                stats.outlet_alias_normalizations.append(
                    {
                        "sheet": sheet.sheet_name,
                        "source_row": norm["_source_row"],
                        "raw": raw_outlet,
                        "normalized": canonical_outlet,
                    }
                )
        elif sheet.sheet_name == "Purchase invoices":
            raw_bill_to = norm.get("bill_to")
            if raw_bill_to and raw_bill_to.strip().lower() in BILL_TO_CK_ALIASES:
                norm["_canonical_outlet_code"] = "CK"
                norm["_canonical_outlet_name"] = "Central Kitchen"
            else:
                canonical_outlet, was_aliased = normalize_outlet_label(raw_bill_to)
                norm["_canonical_outlet_name"] = canonical_outlet
                if was_aliased:
                    stats.outlet_alias_normalizations.append(
                        {
                            "sheet": sheet.sheet_name,
                            "source_row": norm["_source_row"],
                            "raw": raw_bill_to,
                            "normalized": canonical_outlet,
                        }
                    )

        normalized_rows.append(norm)

    return normalized_rows
