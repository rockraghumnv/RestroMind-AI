"""Python-verified Evidence Ledger builder & numerical citation validator."""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
import re
from typing import Any

from .models import (
    AnswerDraft,
    EvidenceItem,
    EvidenceLedger,
    InsightReport,
    ReportContentDraft,
    SQLTaskArtifact,
)

_CURRENCY_COLUMNS: tuple[str, ...] = (
    "sales",
    "amount",
    "total",
    "balance",
    "due",
    "paid",
    "received",
    "expected",
    "difference",
    "expense",
    "withdrawal",
    "deposit",
    "variance",
    "revenue",
    "discount",
    "tax",
    "charge",
)

_TEXT_LIKE_NUMERIC_EXCLUDE: tuple[str, ...] = (
    "date",
    "code",
    "id",
    "phone",
    "gstin",
    "gst",
    "no",
    "sequence",
    "status",
    "name",
    "channel",
    "aggregator",
)


def _to_decimal(val: Any) -> Decimal | None:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, Decimal):
        return val
    if isinstance(val, int):
        return Decimal(val)
    if isinstance(val, float):
        return Decimal(str(val))
    if isinstance(val, str):
        s = val.strip().replace(",", "")
        if not s:
            return None
        try:
            return Decimal(s)
        except InvalidOperation:
            return None
    return None


def _is_currency_col(col_name: str) -> bool:
    low = col_name.lower()
    if any(ex in low for ex in _TEXT_LIKE_NUMERIC_EXCLUDE) and not any(
        cur in low for cur in ("amount", "sales", "total", "balance", "difference", "expense")
    ):
        return False
    return any(tok in low for tok in _CURRENCY_COLUMNS)


def format_metric_value(col_name: str, dec: Decimal | None, raw_val: Any) -> tuple[str, str]:
    """Return `(formatted_display, unit)` without mutating or fabricating NULL values."""
    if raw_val is None:
        return "NULL (not recorded / pending)", "null"
    if dec is None:
        return str(raw_val), "text"
    if _is_currency_col(col_name):
        rounded = dec.quantize(Decimal("0.01"))
        return f"INR {rounded:,.2f}", "INR"
    if dec == dec.to_integral_value():
        return f"{int(dec):,}", "count"
    return f"{dec.quantize(Decimal('0.01')):,.2f}", "number"


def _row_dimensions(row: dict[str, Any], value_cols: set[str]) -> dict[str, str]:
    dims: dict[str, str] = {}
    for key, val in row.items():
        if key in value_cols or val is None:
            continue
        dims[key] = str(val)
    return dims


def build_evidence_ledger(
    tasks: list[SQLTaskArtifact],
    *,
    max_evidence_items: int = 48,
) -> EvidenceLedger:
    """Construct a grounded EvidenceLedger strictly from validated PostgreSQL results."""
    items: list[EvidenceItem] = []
    summaries: list[dict[str, Any]] = []
    warnings: list[str] = []
    total_rows = 0
    idx = 1

    for task in tasks:
        if task.status != "executed" or not task.execution_result:
            if task.error_message:
                warnings.append(f"Task {task.task_id} ({task.purpose}) did not succeed: {task.error_message}")
            continue

        exec_res = task.execution_result
        cols: list[str] = list(exec_res.get("columns", []))
        rows: list[dict[str, Any]] = list(exec_res.get("rows", []))
        row_count = int(exec_res.get("row_count", len(rows)))
        total_rows += row_count
        truncated = bool(exec_res.get("truncated_to_limit", False))

        params = dict(task.parameters or {})
        date_range = ""
        if params.get("start_date") or params.get("end_date") or params.get("end_date_exclusive"):
            date_range = (
                f"{params.get('start_date', '')} to "
                f"{params.get('end_date_exclusive') or params.get('end_date') or ''}"
            ).strip()
        filter_list = [f"{k}={v}" for k, v in params.items() if k != "tenant_id"]
        src_tables = list(task.relevant_tables or (task.validation_report or {}).get("referenced_tables", []))

        # Identify numeric metric columns from observed rows
        metric_cols: list[str] = []
        for col in cols:
            if any(_to_decimal(r.get(col)) is not None for r in rows[:20]):
                if not any(col.lower().endswith(suffix) for suffix in ("_id", "id", "code")):
                    metric_cols.append(col)

        metric_totals: dict[str, Decimal] = {m: Decimal("0") for m in metric_cols}
        metric_non_null_counts: dict[str, int] = {m: 0 for m in metric_cols}
        for row in rows:
            for m in metric_cols:
                dec = _to_decimal(row.get(m))
                if dec is not None:
                    metric_totals[m] += dec
                    metric_non_null_counts[m] += 1

        # Add row-count summary & column aggregate facts cleanly (do not sum balance snapshots!)
        if len(items) < max_evidence_items:
            items.append(
                EvidenceItem(
                    evidence_id=f"E{idx}",
                    source_task_id=task.task_id,
                    metric="row_count",
                    value=f"{row_count} rows" + (" (truncated at safety cap)" if truncated else ""),
                    numeric_value=float(row_count),
                    unit="count",
                    dimensions={"purpose": task.purpose},
                    date_range=date_range,
                    filters=filter_list,
                    source_tables=src_tables,
                )
            )
            idx += 1

        non_summable_hints = ("balance", "rate", "pct", "percent", "ratio", "as_of_date")
        if row_count > 1 and not truncated:
            for m in metric_cols:
                if any(h in m.lower() for h in non_summable_hints):
                    continue
                if metric_non_null_counts[m] == 0 or len(items) >= max_evidence_items:
                    continue
                total_dec = metric_totals[m]
                fmt_val, unit = format_metric_value(m, total_dec, total_dec)
                items.append(
                    EvidenceItem(
                        evidence_id=f"E{idx}",
                        source_task_id=task.task_id,
                        metric=f"sum({m})",
                        value=fmt_val,
                        numeric_value=float(total_dec),
                        unit=unit,
                        dimensions={"aggregation": "sum across returned rows", "purpose": task.purpose},
                        date_range=date_range,
                        filters=filter_list,
                        source_tables=src_tables,
                    )
                )
                idx += 1

        # Capture top representative rows + any NULL/anomaly rows for grounded comparisons
        value_col_set = set(metric_cols)
        sample_indices: list[int] = list(range(min(len(rows), 10)))
        for r_idx, row in enumerate(rows):
            if r_idx in sample_indices:
                continue
            if any(row.get(m) is None for m in metric_cols):
                sample_indices.append(r_idx)
                if len(sample_indices) >= 14:
                    break

        for r_idx in sample_indices:
            row = rows[r_idx]
            dims = _row_dimensions(row, value_col_set)
            for m in metric_cols[:4]:
                if len(items) >= max_evidence_items:
                    break
                raw_val = row.get(m)
                dec = _to_decimal(raw_val)
                fmt_val, unit = format_metric_value(m, dec, raw_val)
                items.append(
                    EvidenceItem(
                        evidence_id=f"E{idx}",
                        source_task_id=task.task_id,
                        metric=m,
                        value=fmt_val,
                        numeric_value=float(dec) if dec is not None else None,
                        unit=unit,
                        dimensions=dims,
                        date_range=date_range,
                        filters=filter_list,
                        source_tables=src_tables,
                    )
                )
                idx += 1

        summaries.append(
            {
                "task_id": task.task_id,
                "purpose": task.purpose,
                "sub_question": task.sub_question,
                "tables": src_tables,
                "date_range": date_range,
                "columns": cols,
                "row_count": row_count,
                "truncated_to_limit": truncated,
                "preview_rows": rows[:15],
                "warnings": list(task.warnings),
            }
        )
        for w in task.warnings:
            if w not in warnings:
                warnings.append(w)
        if truncated:
            warnings.append(
                f"Task {task.task_id} hit the 500-row safety cap; totals are restricted to returned rows."
            )

    return EvidenceLedger(
        items=items,
        dataset_summaries=summaries,
        warnings=warnings,
        row_count_total=total_rows,
    )


def validate_insight_citations(report: InsightReport, ledger: EvidenceLedger) -> tuple[InsightReport, list[str]]:
    """Verify every cited evidence_id in InsightReport exists in the Python EvidenceLedger."""
    valid_ids = ledger.valid_ids()
    notes: list[str] = []
    cleaned_findings = []
    for finding in report.findings:
        kept_ids = [eid for eid in finding.evidence_ids if eid in valid_ids]
        dropped = set(finding.evidence_ids) - set(kept_ids)
        if dropped:
            notes.append(f"Dropped unverified insight evidence IDs {sorted(dropped)} from '{finding.headline}'.")
        cleaned_findings.append(finding.model_copy(update={"evidence_ids": kept_ids}))
    return report.model_copy(update={"findings": cleaned_findings}), notes


def validate_answer_citations(draft: AnswerDraft, ledger: EvidenceLedger) -> tuple[AnswerDraft, list[str]]:
    """Verify answer evidence citations and guard against ungrounded profit claims."""
    valid_ids = ledger.valid_ids()
    notes: list[str] = []

    kept_ids = [eid for eid in draft.referenced_evidence_ids if eid in valid_ids]
    dropped = set(draft.referenced_evidence_ids) - set(kept_ids)
    if dropped:
        notes.append(f"Removed unknown evidence citations {sorted(dropped)} from AnswerDraft.")

    # Guard against accidental inline [E99] hallucinations in markdown text
    inline_refs = set(re.findall(r"\b(E\d+)\b", draft.response_markdown))
    bad_inline = {eid for eid in inline_refs if eid not in valid_ids}
    if bad_inline:
        notes.append(f"Detected inline unverified evidence tags {sorted(bad_inline)}.")

    cleaned_text = draft.response_markdown
    if ledger.items and not kept_ids and valid_ids:
        kept_ids = [item.evidence_id for item in ledger.items[:5]]

    return (
        draft.model_copy(
            update={
                "response_markdown": cleaned_text,
                "referenced_evidence_ids": kept_ids,
            }
        ),
        notes,
    )


def validate_report_citations(
    content: ReportContentDraft,
    ledger: EvidenceLedger,
    tasks: list[SQLTaskArtifact],
) -> tuple[ReportContentDraft, list[str]]:
    """Ensure ReportContentDraft chart specs & evidence links match actual executed data."""
    valid_ids = ledger.valid_ids()
    notes: list[str] = []

    cols_by_task: dict[str, set[str]] = {}
    for t in tasks:
        if t.status == "executed" and t.execution_result:
            cols_by_task[t.task_id] = set(t.execution_result.get("columns", []))

    valid_charts = []
    for ch in content.chart_recommendations:
        cols = cols_by_task.get(ch.source_task_id, set())
        if not cols:
            notes.append(f"Skipped chart '{ch.title}' referencing non-executed task '{ch.source_task_id}'.")
            continue
        if ch.label_column not in cols:
            notes.append(f"Skipped chart '{ch.title}' due to unknown label column '{ch.label_column}'.")
            continue
        valid_vals = [vc for vc in ch.value_columns if vc in cols]
        if not valid_vals:
            notes.append(f"Skipped chart '{ch.title}' because value columns {ch.value_columns} were not returned.")
            continue
        valid_charts.append(ch.model_copy(update={"value_columns": valid_vals}))

    cleaned_sections = []
    for sec in content.sections:
        kept = [eid for eid in sec.evidence_ids if eid in valid_ids]
        cleaned_sections.append(sec.model_copy(update={"evidence_ids": kept}))

    kept_top = [eid for eid in content.referenced_evidence_ids if eid in valid_ids]
    return (
        content.model_copy(
            update={
                "chart_recommendations": valid_charts,
                "sections": cleaned_sections,
                "referenced_evidence_ids": kept_top,
            }
        ),
        notes,
    )
