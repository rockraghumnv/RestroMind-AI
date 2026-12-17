"""Pydantic contracts for independent PDF & chart report generation."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field


class KPIItem(BaseModel):
    """Headline metric card displayed near the top of the PDF report."""

    label: str
    value: str
    subtext: str = ""


class ReportSection(BaseModel):
    """Structured narrative section rendered in the PDF."""

    heading: str
    body: str


class ReportTableData(BaseModel):
    """Verified tabular dataset included as a formatted ReportLab table."""

    title: str
    columns: list[str]
    rows: list[list[str]]
    caption: str = ""


class ReportChartSpec(BaseModel):
    """Specification used by chart_generator to plot verified task rows."""

    chart_id: str
    title: str
    chart_type: Literal["bar", "grouped_bar", "line"] = "bar"
    labels: list[str]
    series: dict[str, list[float]]
    y_axis_label: str = "Amount (INR)"


class ReportBuildRequest(BaseModel):
    """Complete self-contained input payload to build a PDF analytics report."""

    title: str
    subtitle: str = "RestroMind AI Analytics Report"
    tenant_label: str
    reporting_period: str
    generated_at_utc: str
    executive_summary: str
    kpis: list[KPIItem] = Field(default_factory=list)
    sections: list[ReportSection] = Field(default_factory=list)
    tables: list[ReportTableData] = Field(default_factory=list)
    charts: list[ReportChartSpec] = Field(default_factory=list)
    recommendations: list[str] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)
    methodology_notes: list[str] = Field(default_factory=list)


class ReportBuildResult(BaseModel):
    """Metadata describing the generated temporary PDF artifact."""

    pdf_path: str
    filename: str
    size_bytes: int
    chart_count: int = 0
    table_count: int = 0
    generated_at_utc: str

    def delete_file(self) -> bool:
        """Remove temporary PDF file safely after delivery."""
        path = Path(self.pdf_path)
        if path.exists():
            path.unlink()
            return True
        return False
