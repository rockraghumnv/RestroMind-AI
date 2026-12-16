"""Framework-agnostic ingestion pipeline orchestration, reporting, and CLI entrypoint."""

from __future__ import annotations

import argparse
import json
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session, sessionmaker

from backend.app.database import get_session_factory

from .exceptions import ApprovalRequiredError, ReconciliationError, ValidationFailedError
from .file_inspector import FileInspectionResult, inspect_file
from .loader import LoadResult, load_validated_workbook
from .mapping import INGESTION_SHEET_ORDER
from .normalizer import NormalizationStats, normalize_sheet
from .reconciler import (
    ReconciliationCheck,
    parse_summary_sheet,
    reconcile_in_memory,
)
from .reference_resolver import (
    ResolutionReport,
    build_reference_registry,
    resolve_all_references,
)
from .validator import ValidationResult, validate_normalized_sheets

DEFAULT_REPORT_DIR = Path("logs/ingestion_reports")
DEFAULT_REJECTED_DIR = Path("data/rejected")


@dataclass
class IngestionConfig:
    """Configuration options controlling a pipeline execution."""

    file_path: str | Path
    tenant_code: str
    tenant_name: str
    mode: str = "dry_run"  # "dry_run" or "import"
    approved: bool = False
    date_order: str = "DMY"  # "DMY" or "STRICT"
    rejection_policy: str = "fail_on_errors"  # "fail_on_errors" or "quarantine_rejected"
    on_duplicate: str = "error"  # "error" or "skip"
    idempotency_key: str | None = None
    report_dir: Path = DEFAULT_REPORT_DIR
    rejected_dir: Path = DEFAULT_REJECTED_DIR
    write_reports: bool = True


@dataclass
class IngestionReport:
    """Complete dry-run or import audit report."""

    batch_id: str
    mode: str
    status: str
    tenant_code: str
    tenant_name: str
    generated_at: str
    file_info: dict[str, Any]
    sheet_summaries: dict[str, dict[str, Any]]
    totals: dict[str, int]
    normalization: dict[str, Any]
    resolution: dict[str, Any]
    duplicates: list[dict[str, Any]]
    reconciliation_checks: list[dict[str, Any]]
    reconciliation_passed: bool
    database_load: dict[str, Any] | None = None
    report_files: dict[str, str] = field(default_factory=dict)


def _json_default(obj: Any) -> Any:
    if isinstance(obj, Decimal):
        return str(obj)
    if isinstance(obj, uuid.UUID):
        return str(obj)
    if isinstance(obj, Path):
        return str(obj)
    return str(obj)


def _serialize_checks(checks: list[ReconciliationCheck]) -> list[dict[str, Any]]:
    return [
        {
            "check_name": c.check_name,
            "source_value": str(c.source_value),
            "calculated_value": str(c.calculated_value),
            "difference": str(c.difference),
            "tolerance": str(c.tolerance),
            "passed": c.passed,
            "explanation": c.explanation,
        }
        for c in checks
    ]


def _render_markdown_report(report: IngestionReport) -> str:
    lines = [
        f"# RestroMind AI Ingestion Report — `{report.mode.upper()}`",
        "",
        f"- **Batch ID**: `{report.batch_id}`",
        f"- **Status**: `{report.status}`",
        f"- **Tenant**: `{report.tenant_code}` ({report.tenant_name})",
        f"- **Source File**: `{report.file_info['filename']}` (SHA-256: `{report.file_info['sha256_hash']}`)",
        f"- **Generated At**: `{report.generated_at}`",
        "",
        "## Row Summary by Worksheet",
        "",
        "| Worksheet | Total | Accepted | Rejected | Skipped | Flagged for Review |",
        "| --- | ---: | ---: | ---: | ---: | ---: |",
    ]
    for name in INGESTION_SHEET_ORDER:
        s = report.sheet_summaries.get(name, {})
        lines.append(
            f"| {name} | {s.get('total_rows', 0)} | {s.get('accepted_rows', 0)} | "
            f"{s.get('rejected_rows', 0)} | {s.get('skipped_rows', 0)} | "
            f"{s.get('flagged_for_review_rows', 0)} |"
        )
    t = report.totals
    lines.extend(
        [
            f"| **TOTAL** | **{t['total_rows']}** | **{t['accepted_rows']}** | "
            f"**{t['rejected_rows']}** | **{t['skipped_rows']}** | "
            f"**{t['flagged_for_review_rows']}** |",
            "",
            "## Financial Reconciliation Checks",
            "",
            "| Check | Source | Calculated | Diff | Status |",
            "| --- | ---: | ---: | ---: | --- |",
        ]
    )
    for c in report.reconciliation_checks:
        status_txt = "PASS" if c["passed"] else "FAIL"
        lines.append(
            f"| {c['check_name']} | {c['source_value']} | {c['calculated_value']} | "
            f"{c['difference']} | {status_txt} |"
        )
    if report.database_load:
        lines.extend(["", "## Database Load Counts", ""])
        for tbl, cnt in report.database_load.get("inserted_counts", {}).items():
            lines.append(f"- `{tbl}`: inserted `{cnt}`")
    return "\n".join(lines) + "\n"


class IngestionPipeline:
    """Reusable workbook ingestion service usable by CLI, FastAPI, or workers."""

    def __init__(self, session_factory: sessionmaker[Session] | None = None) -> None:
        self._session_factory = session_factory

    def run(self, config: IngestionConfig) -> IngestionReport:
        if config.mode not in {"dry_run", "import"}:
            raise ValueError(f"Unsupported mode: {config.mode!r}")
        if config.mode == "import" and not config.approved:
            raise ApprovalRequiredError(
                "Import mode requires explicit approval (approved=True / --approve)."
            )

        batch_id = uuid.uuid4()
        inspection: FileInspectionResult = inspect_file(config.file_path)

        from .workbook_reader import read_workbook

        payload = read_workbook(inspection.file_path)

        norm_stats = NormalizationStats()
        normalized_sheets = {
            sheet_name: normalize_sheet(
                sheet_data, date_order=config.date_order, stats=norm_stats
            )
            for sheet_name, sheet_data in payload.sheets.items()
        }

        registry = build_reference_registry(normalized_sheets)
        resolution: ResolutionReport = resolve_all_references(normalized_sheets, registry)
        validation: ValidationResult = validate_normalized_sheets(normalized_sheets)

        if validation.rejected and config.write_reports:
            config.rejected_dir.mkdir(parents=True, exist_ok=True)
            rej_path = config.rejected_dir / f"rejected_{batch_id}.json"
            rej_path.write_text(
                json.dumps(
                    [asdict(r) for r in validation.rejected],
                    indent=2,
                    default=_json_default,
                ),
                encoding="utf-8",
            )

        if validation.rejected and config.rejection_policy == "fail_on_errors":
            if config.mode == "import":
                raise ValidationFailedError(
                    f"Validation rejected {validation.total_rejected} row(s); import aborted."
                )

        summary_targets = parse_summary_sheet(payload.summary_raw_rows)
        recon_checks = reconcile_in_memory(summary_targets, validation.accepted_by_sheet)
        recon_passed = all(c.passed for c in recon_checks)

        if not recon_passed and config.mode == "import":
            failed_names = [c.check_name for c in recon_checks if not c.passed]
            raise ReconciliationError(
                f"In-memory financial reconciliation failed for checks: {failed_names}"
            )

        load_dict: dict[str, Any] | None = None
        status = "dry_run_passed" if (recon_passed and validation.total_rejected == 0) else "dry_run_issues"

        if config.mode == "import":
            factory = self._session_factory or get_session_factory()
            load_res: LoadResult = load_validated_workbook(
                factory,
                batch_id=batch_id,
                tenant_code=config.tenant_code,
                tenant_name=config.tenant_name,
                source_name=inspection.filename,
                source_file_hash=inspection.sha256_hash,
                accepted_by_sheet=validation.accepted_by_sheet,
                summary_targets=summary_targets,
                audit_metadata=payload.audit_metadata,
                idempotency_key=config.idempotency_key,
                on_duplicate=config.on_duplicate,
            )
            status = load_res.status
            load_dict = {
                "batch_id": str(load_res.batch_id),
                "tenant_id": str(load_res.tenant_id),
                "status": load_res.status,
                "inserted_counts": load_res.inserted_counts,
                "db_total_counts": load_res.db_total_counts,
                "post_import_reconciliation": _serialize_checks(
                    load_res.post_import_reconciliation
                ),
            }

        totals = {
            "total_rows": sum(s.total_rows for s in validation.summaries.values()),
            "accepted_rows": validation.total_accepted,
            "rejected_rows": validation.total_rejected,
            "skipped_rows": validation.total_skipped,
            "flagged_for_review_rows": validation.total_flagged_for_review,
        }

        report = IngestionReport(
            batch_id=str(batch_id),
            mode=config.mode,
            status=status,
            tenant_code=config.tenant_code,
            tenant_name=config.tenant_name,
            generated_at=datetime.now(timezone.utc).isoformat(),
            file_info={
                "filename": inspection.filename,
                "size_bytes": inspection.size_bytes,
                "sha256_hash": inspection.sha256_hash,
                "workbook_variant": inspection.workbook_variant,
                "sheet_names": inspection.sheet_names,
            },
            sheet_summaries={
                k: asdict(v) for k, v in validation.summaries.items()
            },
            totals=totals,
            normalization={
                "date_native_count": norm_stats.date_native_count,
                "date_string_parsed_count": norm_stats.date_string_parsed_count,
                "date_ambiguous_count": norm_stats.date_ambiguous_count,
                "date_unparseable_count": norm_stats.date_unparseable_count,
                "outlet_alias_normalization_count": len(
                    norm_stats.outlet_alias_normalizations
                ),
                "outlet_alias_normalizations": norm_stats.outlet_alias_normalizations[:20],
                "truncated_narration_count": norm_stats.truncated_narration_count,
                "truncated_narration_samples": norm_stats.truncated_narration_samples,
            },
            resolution={
                "resolved_counts": resolution.resolved_counts,
                "unresolved_reference_count": len(resolution.unresolved_references),
                "unresolved_references": resolution.unresolved_references,
                "review_flag_count": len(resolution.review_flags),
                "review_flag_breakdown": _summarize_flags(resolution.review_flags),
            },
            duplicates=validation.duplicate_keys,
            reconciliation_checks=_serialize_checks(recon_checks),
            reconciliation_passed=recon_passed,
            database_load=load_dict,
        )

        if config.write_reports:
            config.report_dir.mkdir(parents=True, exist_ok=True)
            json_path = config.report_dir / f"{config.mode}_{batch_id}.json"
            md_path = config.report_dir / f"{config.mode}_{batch_id}.md"
            json_path.write_text(
                json.dumps(asdict(report), indent=2, default=_json_default),
                encoding="utf-8",
            )
            md_path.write_text(_render_markdown_report(report), encoding="utf-8")
            report.report_files = {"json": str(json_path), "markdown": str(md_path)}

        return report


def _summarize_flags(flags: list[dict[str, Any]]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for flag in flags:
        code = flag["code"]
        counts[code] = counts.get(code, 0) + 1
    return counts


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="RestroMind AI Phase 1 Excel/CSV Ingestion Pipeline"
    )
    parser.add_argument("--file", required=True, help="Path to workbook file")
    parser.add_argument("--tenant-code", required=True, help="Tenant code (e.g. NAMMA_OOTA)")
    parser.add_argument("--tenant-name", required=True, help="Tenant display name")
    parser.add_argument(
        "--mode",
        choices=["dry_run", "import"],
        default="dry_run",
        help="Pipeline mode (default: dry_run)",
    )
    parser.add_argument(
        "--approve",
        action="store_true",
        help="Explicit approval flag required for --mode import",
    )
    parser.add_argument(
        "--date-order",
        choices=["DMY", "STRICT"],
        default="DMY",
        help="String date parsing policy (default: DMY)",
    )
    parser.add_argument(
        "--on-duplicate",
        choices=["error", "skip"],
        default="error",
        help="Idempotency policy when same file hash was already imported",
    )
    args = parser.parse_args(argv)

    pipeline = IngestionPipeline()
    report = pipeline.run(
        IngestionConfig(
            file_path=args.file,
            tenant_code=args.tenant_code,
            tenant_name=args.tenant_name,
            mode=args.mode,
            approved=args.approve,
            date_order=args.date_order,
            on_duplicate=args.on_duplicate,
        )
    )
    print(
        json.dumps(
            {
                "batch_id": report.batch_id,
                "mode": report.mode,
                "status": report.status,
                "totals": report.totals,
                "reconciliation_passed": report.reconciliation_passed,
                "report_files": report.report_files,
            },
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
