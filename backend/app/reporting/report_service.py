"""Independent high-level PDFReportService turning verified analytics artifacts into PDFs."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
import logging
from pathlib import Path
import re
from typing import Any
import uuid

from ..analytics_engine.agents.evidence import _to_decimal, format_metric_value
from ..analytics_engine.agents.models import (
    EvidenceLedger,
    InsightReport,
    ReportContentDraft,
    SQLTaskArtifact,
)
from .chart_generator import generate_chart_image
from .pdf_builder import build_pdf_document
from .report_models import (
    KPIItem,
    ReportBuildRequest,
    ReportBuildResult,
    ReportChartSpec,
    ReportSection,
    ReportTableData,
)

logger = logging.getLogger(__name__)


def _sanitize_filename(text: str) -> str:
    slug = re.sub(r"[^a-zA-Z0-9_-]+", "_", text).strip("_").lower()
    return (slug[:48] or "restromind_report")


def _extract_chart_specs(
    content: ReportContentDraft,
    tasks_by_id: dict[str, SQLTaskArtifact],
) -> list[ReportChartSpec]:
    specs: list[ReportChartSpec] = []
    for idx, rec in enumerate(content.chart_recommendations[:3], start=1):
        task = tasks_by_id.get(rec.source_task_id)
        if not task or not task.execution_result:
            continue
        rows = list(task.execution_result.get("rows", []))[: rec.max_items]
        if not rows:
            continue

        labels: list[str] = []
        series: dict[str, list[float]] = {vc: [] for vc in rec.value_columns}
        for row in rows:
            labels.append(str(row.get(rec.label_column) or "N/A"))
            for vc in rec.value_columns:
                dec = _to_decimal(row.get(vc))
                series[vc].append(float(dec) if dec is not None else 0.0)

        specs.append(
            ReportChartSpec(
                chart_id=f"chart_{idx}",
                title=rec.title,
                chart_type=rec.chart_type,
                labels=labels,
                series=series,
                y_axis_label=rec.y_axis_label,
            )
        )
    return specs


def _build_kpis_from_ledger(ledger: EvidenceLedger) -> list[KPIItem]:
    kpis: list[KPIItem] = []
    for item in ledger.items:
        if item.metric.startswith("sum(") and item.unit in {"INR", "count", "number"}:
            metric_clean = item.metric[4:-1].replace("_", " ").title()
            kpis.append(
                KPIItem(
                    label=f"Total {metric_clean}",
                    value=item.value,
                    subtext=item.date_range or item.source_task_id,
                )
            )
        if len(kpis) >= 4:
            break
    if not kpis:
        for item in ledger.items[:4]:
            if item.unit in {"INR", "count"}:
                kpis.append(
                    KPIItem(
                        label=item.metric.replace("_", " ").title(),
                        value=item.value,
                        subtext=", ".join(f"{k}: {v}" for k, v in list(item.dimensions.items())[:2]),
                    )
                )
    return kpis[:4]


def _format_table_from_task(task: SQLTaskArtifact, *, max_rows: int = 80) -> ReportTableData | None:
    if task.status != "executed" or not task.execution_result:
        return None
    cols: list[str] = list(task.execution_result.get("columns", []))
    raw_rows: list[dict[str, Any]] = list(task.execution_result.get("rows", []))
    if not cols or not raw_rows:
        return None

    formatted_rows: list[list[str]] = []
    for row in raw_rows[:max_rows]:
        row_cells: list[str] = []
        for c in cols:
            raw_v = row.get(c)
            if raw_v is None:
                row_cells.append("NULL")
                continue
            dec: Decimal | None = _to_decimal(raw_v) if not any(
                skip in c.lower() for skip in ("code", "id", "date", "phone", "gst")
            ) else None
            if dec is not None:
                disp, _ = format_metric_value(c, dec, raw_v)
                row_cells.append(disp)
            else:
                row_cells.append(str(raw_v))
        formatted_rows.append(row_cells)

    caption = f"Source tables: {', '.join(task.relevant_tables)} | Total rows: {len(raw_rows)}"
    if len(raw_rows) > max_rows:
        caption += f" (showing top {max_rows} rows)"

    return ReportTableData(
        title=f"Dataset {task.task_id.upper()}: {task.purpose}",
        columns=[c.replace("_", " ").title() for c in cols],
        rows=formatted_rows,
        caption=caption,
    )


class PDFReportService:
    """Reusable PDF generation service (independent of Telegram & LangGraph)."""

    def __init__(self, output_dir: Path | str = Path("data/generated_reports")) -> None:
        self._output_dir = Path(output_dir)

    def build_report(self, request: ReportBuildRequest) -> ReportBuildResult:
        """Build a PDF report directly from an explicit ReportBuildRequest."""
        self._output_dir.mkdir(parents=True, exist_ok=True)
        run_tag = uuid.uuid4().hex[:8]
        filename = f"{_sanitize_filename(request.title)}_{run_tag}.pdf"
        pdf_path = self._output_dir / filename
        tmp_chart_dir = self._output_dir / f".tmp_charts_{run_tag}"

        rendered_charts: list[tuple[str, Path]] = []
        try:
            for spec in request.charts:
                chart_path = tmp_chart_dir / f"{spec.chart_id}.png"
                generated = generate_chart_image(spec, chart_path)
                if generated is not None:
                    rendered_charts.append((spec.title, generated))

            return build_pdf_document(
                request,
                output_pdf_path=pdf_path,
                chart_image_paths=rendered_charts,
            )
        finally:
            for _title, p in rendered_charts:
                try:
                    if p.exists():
                        p.unlink()
                except OSError:
                    logger.warning("Could not delete temp chart file %s", p)
            if tmp_chart_dir.exists():
                try:
                    tmp_chart_dir.rmdir()
                except OSError:
                    pass

    def build_from_analytics_artifacts(
        self,
        *,
        tenant_label: str,
        reporting_period: str,
        content: ReportContentDraft,
        ledger: EvidenceLedger,
        insights: InsightReport,
        tasks: list[SQLTaskArtifact],
    ) -> ReportBuildResult:
        """Translate verified LangGraph analytics artifacts into a styled executive PDF."""
        now_utc = datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S UTC")
        tasks_by_id = {t.task_id: t for t in tasks if t.status == "executed"}

        sections = [
            ReportSection(heading=s.heading, body=s.body)
            for s in content.sections
        ]
        tables: list[ReportTableData] = []
        for task in tasks:
            tbl = _format_table_from_task(task)
            if tbl is not None:
                tables.append(tbl)

        charts = _extract_chart_specs(content, tasks_by_id)
        limitations = list(dict.fromkeys([*content.limitations, *insights.data_limitations, *ledger.warnings]))
        recommendations = list(dict.fromkeys([*content.recommendations, *insights.recommended_actions]))

        request = ReportBuildRequest(
            title=content.report_title,
            subtitle=content.subtitle or "RestroMind AI Operational & Financial Intelligence",
            tenant_label=tenant_label,
            reporting_period=content.reporting_period or reporting_period or "Selected Period",
            generated_at_utc=now_utc,
            executive_summary=content.executive_summary,
            kpis=_build_kpis_from_ledger(ledger),
            sections=sections,
            tables=tables,
            charts=charts,
            recommendations=recommendations,
            limitations=limitations,
            methodology_notes=list(content.methodology_notes),
        )
        return self.build_report(request)
