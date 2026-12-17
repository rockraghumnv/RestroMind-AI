"""ReportLab PDF document builder assembling tables, charts, and executive narrative."""

from __future__ import annotations

from pathlib import Path

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.platypus import Image, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from .report_models import ReportBuildRequest, ReportBuildResult
from .report_templates import (
    BORDER,
    LIGHT_BG,
    NAVY,
    ROW_ALT,
    TEAL,
    WARN_BG,
    build_report_styles,
    draw_page_furniture,
    safe_paragraph,
)


def _looks_numeric(cell_text: str) -> bool:
    stripped = cell_text.strip()
    if not stripped:
        return False
    if stripped.startswith(("INR ", "-", "+")) and any(ch.isdigit() for ch in stripped):
        return True
    cleaned = stripped.replace(",", "").replace(".", "").lstrip("-")
    return cleaned.isdigit()


def build_pdf_document(
    request: ReportBuildRequest,
    *,
    output_pdf_path: Path,
    chart_image_paths: list[tuple[str, Path]],
) -> ReportBuildResult:
    """Render a multi-section executive PDF from verified ReportBuildRequest inputs."""
    output_pdf_path.parent.mkdir(parents=True, exist_ok=True)
    styles = build_report_styles()

    doc = SimpleDocTemplate(
        str(output_pdf_path),
        pagesize=A4,
        leftMargin=16 * mm,
        rightMargin=16 * mm,
        topMargin=16 * mm,
        bottomMargin=18 * mm,
        title=request.title,
        author="RestroMind AI",
    )
    usable_width = doc.width
    story: list = []

    # 1. Navy Title Banner
    banner_rows = [
        [safe_paragraph(request.title, styles["RMTitle"])],
        [safe_paragraph(request.subtitle, styles["RMSubtitle"])],
    ]
    banner = Table(banner_rows, colWidths=[usable_width])
    banner.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, -1), NAVY),
                ("LEFTPADDING", (0, 0), (-1, -1), 12),
                ("RIGHTPADDING", (0, 0), (-1, -1), 12),
                ("TOPPADDING", (0, 0), (0, 0), 10),
                ("BOTTOMPADDING", (0, 0), (0, 0), 2),
                ("TOPPADDING", (0, 1), (0, 1), 0),
                ("BOTTOMPADDING", (0, 1), (0, 1), 10),
            ]
        )
    )
    story.append(banner)
    story.append(Spacer(1, 6))

    # 2. Metadata Bar
    meta_table = Table(
        [
            [
                safe_paragraph(f"<b>Organization:</b> {request.tenant_label}", styles["RMTableCell"]),
                safe_paragraph(f"<b>Period:</b> {request.reporting_period}", styles["RMTableCell"]),
                safe_paragraph(f"<b>Generated UTC:</b> {request.generated_at_utc}", styles["RMTableCell"]),
            ]
        ],
        colWidths=[usable_width * 0.34, usable_width * 0.33, usable_width * 0.33],
    )
    meta_table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, -1), LIGHT_BG),
                ("BOX", (0, 0), (-1, -1), 0.5, BORDER),
                ("INNERGRID", (0, 0), (-1, -1), 0.3, BORDER),
                ("TOPPADDING", (0, 0), (-1, -1), 5),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
                ("LEFTPADDING", (0, 0), (-1, -1), 6),
                ("RIGHTPADDING", (0, 0), (-1, -1), 6),
            ]
        )
    )
    story.append(meta_table)
    story.append(Spacer(1, 8))

    # 3. KPI Cards (up to 4 across cleanly)
    if request.kpis:
        kpi_subset = request.kpis[:4]
        kpi_row = []
        col_w = usable_width / len(kpi_subset)
        for kpi in kpi_subset:
            cell_html = [
                safe_paragraph(kpi.label.upper(), styles["RMKpiLabel"]),
                safe_paragraph(kpi.value, styles["RMKpiValue"]),
            ]
            if kpi.subtext:
                cell_html.append(safe_paragraph(kpi.subtext, styles["RMMuted"]))
            kpi_row.append(cell_html)
        kpi_tbl = Table([kpi_row], colWidths=[col_w] * len(kpi_subset))
        kpi_tbl.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, -1), LIGHT_BG),
                    ("BOX", (0, 0), (-1, -1), 0.6, TEAL),
                    ("INNERGRID", (0, 0), (-1, -1), 0.4, BORDER),
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                    ("TOPPADDING", (0, 0), (-1, -1), 6),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
                    ("LEFTPADDING", (0, 0), (-1, -1), 6),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 6),
                ]
            )
        )
        story.append(kpi_tbl)
        story.append(Spacer(1, 8))

    # 4. Executive Summary
    story.append(safe_paragraph("Executive Summary", styles["RMHeading"]))
    story.append(safe_paragraph(request.executive_summary, styles["RMBody"]))

    # 5. Charts
    charts_rendered = 0
    if chart_image_paths:
        story.append(safe_paragraph("Visual Analysis", styles["RMHeading"]))
        for _chart_title, img_path in chart_image_paths:
            if not img_path.exists():
                continue
            img = Image(str(img_path))
            max_w = usable_width * 0.96
            aspect = img.imageHeight / max(1, img.imageWidth)
            img.drawWidth = max_w
            img.drawHeight = min(max_w * aspect, 78 * mm)
            story.append(img)
            story.append(Spacer(1, 6))
            charts_rendered += 1

    # 6. Narrative Sections
    for sec in request.sections:
        story.append(safe_paragraph(sec.heading, styles["RMHeading"]))
        story.append(safe_paragraph(sec.body, styles["RMBody"]))

    # 7. Detailed Verified Tables
    tables_rendered = 0
    for tbl_data in request.tables:
        if not tbl_data.columns or not tbl_data.rows:
            continue
        story.append(safe_paragraph(tbl_data.title, styles["RMHeading"]))
        if tbl_data.caption:
            story.append(safe_paragraph(tbl_data.caption, styles["RMMuted"]))
            story.append(Spacer(1, 3))

        ncols = len(tbl_data.columns)
        col_widths = [usable_width / ncols] * ncols
        header_row = [safe_paragraph(col, styles["RMTableHeader"]) for col in tbl_data.columns]
        body_rows = []
        for r in tbl_data.rows:
            formatted_cells = []
            for cell_txt in r[:ncols]:
                st = styles["RMTableCellNum"] if _looks_numeric(cell_txt) else styles["RMTableCell"]
                formatted_cells.append(safe_paragraph(cell_txt, st))
            body_rows.append(formatted_cells)

        pdf_tbl = Table([header_row, *body_rows], colWidths=col_widths, repeatRows=1)
        style_cmds = [
            ("BACKGROUND", (0, 0), (-1, 0), NAVY),
            ("BOX", (0, 0), (-1, -1), 0.5, BORDER),
            ("INNERGRID", (0, 0), (-1, -1), 0.3, BORDER),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("TOPPADDING", (0, 0), (-1, -1), 4),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
            ("LEFTPADDING", (0, 0), (-1, -1), 4),
            ("RIGHTPADDING", (0, 0), (-1, -1), 4),
        ]
        for idx in range(1, len(body_rows) + 1):
            if idx % 2 == 0:
                style_cmds.append(("BACKGROUND", (0, idx), (-1, idx), ROW_ALT))
        pdf_tbl.setStyle(TableStyle(style_cmds))
        story.append(pdf_tbl)
        story.append(Spacer(1, 6))
        tables_rendered += 1

    # 8. Recommendations
    if request.recommendations:
        story.append(safe_paragraph("Key Actions & Follow-Up", styles["RMHeading"]))
        for rec in request.recommendations:
            story.append(safe_paragraph(f"- {rec}", styles["RMBody"]))

    # 9. Caveats & Limitations Box
    if request.limitations:
        story.append(safe_paragraph("Limitations & Analytical Caveats", styles["RMHeading"]))
        lim_rows = [[safe_paragraph(f"- {lim}", styles["RMTableCell"])] for lim in request.limitations]
        lim_tbl = Table(lim_rows, colWidths=[usable_width])
        lim_tbl.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, -1), WARN_BG),
                    ("BOX", (0, 0), (-1, -1), 0.5, colors.HexColor("#F59E0B")),
                    ("TOPPADDING", (0, 0), (-1, -1), 4),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
                    ("LEFTPADDING", (0, 0), (-1, -1), 6),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 6),
                ]
            )
        )
        story.append(lim_tbl)
        story.append(Spacer(1, 6))

    # 10. Methodology Notes
    if request.methodology_notes:
        story.append(safe_paragraph("Methodology & Metric Definitions", styles["RMHeading"]))
        for note in request.methodology_notes:
            story.append(safe_paragraph(f"- {note}", styles["RMMuted"]))

    def _on_page(canvas, _doc) -> None:
        draw_page_furniture(
            canvas,
            _doc,
            title=request.title,
            generated_at=request.generated_at_utc,
        )

    doc.build(story, onFirstPage=_on_page, onLaterPages=_on_page)

    return ReportBuildResult(
        pdf_path=str(output_pdf_path),
        filename=output_pdf_path.name,
        size_bytes=output_pdf_path.stat().st_size,
        chart_count=charts_rendered,
        table_count=tables_rendered,
        generated_at_utc=request.generated_at_utc,
    )
