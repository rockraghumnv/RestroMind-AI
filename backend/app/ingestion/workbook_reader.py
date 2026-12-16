"""Workbook reader preserving raw row numbers, identifiers, and summary blocks."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

import openpyxl
import pandas as pd

from .exceptions import WorkbookStructureError
from .mapping import INGESTION_SHEET_ORDER, SHEET_SPECS, normalize_column_header


@dataclass
class SheetData:
    """In-memory representation of a worksheet with preserved Excel row numbers."""

    sheet_name: str
    headers: list[str]
    rows: list[dict[str, Any]]  # Each dict includes "_source_row": int
    dropped_presentation_rows: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class WorkbookPayload:
    """All extracted sheets from a workbook, separated by role."""

    sheets: dict[str, SheetData]
    summary_raw_rows: list[list[Any]]
    readme_lines: list[str]
    audit_metadata: dict[str, list[dict[str, Any]]]


def _is_empty_row(values: list[Any]) -> bool:
    return all(v is None or (isinstance(v, str) and not v.strip()) for v in values)


def _read_sheet_openpyxl(ws: openpyxl.worksheet.worksheet.Worksheet, sheet_name: str) -> SheetData:
    """Read an operational worksheet via openpyxl while keeping exact cell types."""
    all_rows: list[tuple[int, list[Any]]] = []
    for row_idx, row_vals in enumerate(ws.iter_rows(values_only=True), start=1):
        vals = list(row_vals)
        if not _is_empty_row(vals):
            all_rows.append((row_idx, vals))

    if not all_rows:
        raise WorkbookStructureError(f"Worksheet '{sheet_name}' has no non-empty rows.")

    header_pos = 0
    # Handle raw Vendor payables where row 1 is a title banner and headers follow.
    if sheet_name == "Vendor payables":
        for idx, (_, vals) in enumerate(all_rows):
            first = str(vals[0] or "").strip().lower()
            if first in {"as_of_date", "vendor id", "vendor_id"}:
                header_pos = idx
                break

    header_row_num, raw_headers = all_rows[header_pos]
    headers = [normalize_column_header(h) for h in raw_headers]
    spec = SHEET_SPECS.get(sheet_name)

    data_rows: list[dict[str, Any]] = []
    dropped: list[dict[str, Any]] = []

    # Extract as_of_date from Vendor payables title banner if absent as column (raw files).
    inferred_as_of_date: date | None = None
    if sheet_name == "Vendor payables" and "as_of_date" not in headers and header_pos > 0:
        from datetime import datetime as _dt

        for _, r in all_rows[:header_pos]:
            for cell_val in r:
                if isinstance(cell_val, _dt):
                    inferred_as_of_date = cell_val.date()
                    break
                if isinstance(cell_val, date):
                    inferred_as_of_date = cell_val
                    break
            if inferred_as_of_date is not None:
                break
        if inferred_as_of_date is None:
            banner = " ".join(str(x) for _, r in all_rows[:header_pos] for x in r if x)
            match = re.search(r"(\d{1,2}\s+[A-Za-z]{3}\s+\d{4})", banner)
            if match:
                inferred_as_of_date = pd.to_datetime(match.group(1), format="%d %b %Y").date()

    for excel_row_num, vals in all_rows[header_pos + 1 :]:
        record: dict[str, Any] = {"_source_row": excel_row_num}
        for col_idx, col_name in enumerate(headers):
            record[col_name] = vals[col_idx] if col_idx < len(vals) else None

        # Raw Vendor payables includes a presentation Total row at the bottom.
        if sheet_name == "Vendor payables" and str(record.get("vendor_id") or "").strip().lower() == "total":
            dropped.append(record)
            continue

        if sheet_name == "Vendor payables" and "as_of_date" not in record and inferred_as_of_date is not None:
            record["as_of_date"] = inferred_as_of_date

        data_rows.append(record)

    if spec is not None:
        effective_headers = set(headers)
        if sheet_name == "Vendor payables" and inferred_as_of_date is not None:
            effective_headers.add("as_of_date")
        missing = [c for c in spec.required_columns if c not in effective_headers]
        if missing:
            raise WorkbookStructureError(
                f"Worksheet '{sheet_name}' missing required columns: {missing}"
            )

    if "as_of_date" not in headers and inferred_as_of_date is not None:
        headers = ["as_of_date", *headers]

    return SheetData(
        sheet_name=sheet_name,
        headers=headers,
        rows=data_rows,
        dropped_presentation_rows=dropped,
    )


def read_workbook(path: str | Path) -> WorkbookPayload:
    """Read all sheets from an Excel workbook into structured SheetData objects."""
    file_path = Path(path).resolve()
    wb = openpyxl.load_workbook(file_path, read_only=True, data_only=True)
    try:
        sheet_names = set(wb.sheetnames)
        missing_sheets = [s for s in INGESTION_SHEET_ORDER if s not in sheet_names]
        if missing_sheets:
            raise WorkbookStructureError(
                f"Workbook '{file_path.name}' missing required sheets: {missing_sheets}"
            )

        sheets: dict[str, SheetData] = {}
        for sheet_name in INGESTION_SHEET_ORDER:
            sheets[sheet_name] = _read_sheet_openpyxl(wb[sheet_name], sheet_name)

        readme_lines: list[str] = []
        if "Readme" in sheet_names:
            for row in wb["Readme"].iter_rows(values_only=True):
                text_vals = [str(c).strip() for c in row if c is not None and str(c).strip()]
                if text_vals:
                    readme_lines.append(" ".join(text_vals))

        summary_raw_rows: list[list[Any]] = []
        if "Summary" in sheet_names:
            for row in wb["Summary"].iter_rows(values_only=True):
                summary_raw_rows.append(list(row))

        audit_metadata: dict[str, list[dict[str, Any]]] = {}
        for meta_sheet in ("Data_Quality_Report", "Cleaning_Log"):
            if meta_sheet in sheet_names:
                df_meta = pd.read_excel(file_path, sheet_name=meta_sheet)
                audit_metadata[meta_sheet] = df_meta.where(pd.notna(df_meta), None).to_dict("records")

        return WorkbookPayload(
            sheets=sheets,
            summary_raw_rows=summary_raw_rows,
            readme_lines=readme_lines,
            audit_metadata=audit_metadata,
        )
    finally:
        wb.close()
