"""ReportLab visual styling, corporate palette, and header/footer templates."""

from __future__ import annotations

from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.enums import TA_LEFT, TA_RIGHT
from reportlab.lib.styles import ParagraphStyle, StyleSheet1, getSampleStyleSheet
from reportlab.platypus import Paragraph

NAVY = colors.HexColor("#1B365D")
TEAL = colors.HexColor("#0D9488")
SLATE = colors.HexColor("#334155")
MUTED = colors.HexColor("#64748B")
BORDER = colors.HexColor("#CBD5E1")
LIGHT_BG = colors.HexColor("#F8FAFC")
ROW_ALT = colors.HexColor("#F1F5F9")
WARN_BG = colors.HexColor("#FFFBEB")


def build_report_styles() -> StyleSheet1:
    """Return a cohesive custom stylesheet using standard ReportLab fonts."""
    styles = getSampleStyleSheet()
    styles.add(
        ParagraphStyle(
            name="RMTitle",
            fontName="Helvetica-Bold",
            fontSize=18,
            leading=22,
            textColor=colors.white,
            alignment=TA_LEFT,
        )
    )
    styles.add(
        ParagraphStyle(
            name="RMSubtitle",
            fontName="Helvetica",
            fontSize=10,
            leading=13,
            textColor=colors.HexColor("#E2E8F0"),
            alignment=TA_LEFT,
        )
    )
    styles.add(
        ParagraphStyle(
            name="RMHeading",
            fontName="Helvetica-Bold",
            fontSize=12.5,
            leading=16,
            spaceBefore=12,
            spaceAfter=5,
            textColor=NAVY,
        )
    )
    styles.add(
        ParagraphStyle(
            name="RMBody",
            fontName="Helvetica",
            fontSize=9.5,
            leading=13.5,
            spaceAfter=5,
            textColor=SLATE,
        )
    )
    styles.add(
        ParagraphStyle(
            name="RMMuted",
            fontName="Helvetica",
            fontSize=8.2,
            leading=11,
            textColor=MUTED,
        )
    )
    styles.add(
        ParagraphStyle(
            name="RMTableHeader",
            fontName="Helvetica-Bold",
            fontSize=8.2,
            leading=10.5,
            textColor=colors.white,
            alignment=TA_LEFT,
        )
    )
    styles.add(
        ParagraphStyle(
            name="RMTableCell",
            fontName="Helvetica",
            fontSize=8.0,
            leading=10.5,
            textColor=SLATE,
            alignment=TA_LEFT,
        )
    )
    styles.add(
        ParagraphStyle(
            name="RMTableCellNum",
            fontName="Helvetica",
            fontSize=8.0,
            leading=10.5,
            textColor=SLATE,
            alignment=TA_RIGHT,
        )
    )
    styles.add(
        ParagraphStyle(
            name="RMKpiLabel",
            fontName="Helvetica-Bold",
            fontSize=8.0,
            leading=10,
            textColor=MUTED,
        )
    )
    styles.add(
        ParagraphStyle(
            name="RMKpiValue",
            fontName="Helvetica-Bold",
            fontSize=11.5,
            leading=14,
            textColor=NAVY,
        )
    )
    return styles


def safe_paragraph(text: str, style: ParagraphStyle) -> Paragraph:
    """Escape XML entities cleanly and preserve intentional line breaks."""
    escaped = escape(str(text or "")).replace("\n", "<br/>")
    return Paragraph(escaped, style)


def draw_page_furniture(canvas, doc, *, title: str, generated_at: str) -> None:
    """Render clean subtle header rule and page number footer on pages >= 2 and footer on all."""
    canvas.saveState()
    page_num = canvas.getPageNumber()
    width, _ = doc.pagesize

    if page_num > 1:
        canvas.setFont("Helvetica-Bold", 8)
        canvas.setFillColor(MUTED)
        canvas.drawString(doc.leftMargin, doc.pagesize[1] - 28, f"RestroMind AI | {title[:75]}")
        canvas.setStrokeColor(BORDER)
        canvas.setLineWidth(0.5)
        canvas.line(doc.leftMargin, doc.pagesize[1] - 33, width - doc.rightMargin, doc.pagesize[1] - 33)

    canvas.setStrokeColor(BORDER)
    canvas.setLineWidth(0.5)
    canvas.line(doc.leftMargin, 34, width - doc.rightMargin, 34)

    canvas.setFont("Helvetica", 7.8)
    canvas.setFillColor(MUTED)
    canvas.drawString(doc.leftMargin, 22, f"Generated UTC: {generated_at} | RestroMind AI Analytics")
    canvas.drawRightString(width - doc.rightMargin, 22, f"Page {page_num}")
    canvas.restoreState()
