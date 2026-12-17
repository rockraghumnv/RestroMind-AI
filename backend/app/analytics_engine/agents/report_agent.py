"""Report Decision & Gemini-powered Report Content Agent for PDF generation."""

from __future__ import annotations

import json

from ..providers.base import LLMMessage, LLMProvider, ProviderError, TokenUsage
from .evidence import validate_report_citations
from .exceptions import ReportContentError
from .models import (
    AnalyticalPlan,
    EvidenceLedger,
    InsightReport,
    IntentDecision,
    ReportContentDraft,
    ReportDecision,
    SQLTaskArtifact,
)

_REPORT_CONTENT_SYSTEM_PROMPT = """You are the Report Content Agent for RestroMind AI.
Prepare a structured, executive-ready PDF report outline using ONLY verified PostgreSQL datasets, EvidenceLedger items, and InsightReport findings.

Rules:
1. Do NOT invent metrics, tables, or chart data.
2. Only add sections relevant to the question and executed data (do NOT pad with irrelevant boilerplate).
3. For `chart_recommendations`, choose 1-3 charts that genuinely visualize returned datasets:
   - `source_task_id` MUST exist in `dataset_summaries`.
   - `label_column` MUST be a real column name in that task's `columns`.
   - `value_columns` MUST be real numeric column names in that task's `columns`.
   - Prefer `bar` for ranking outlets/vendors/categories, `grouped_bar` for outlet vs sales/purchases/petty_cash or expected vs received comparisons, `line` for date trends.
4. Cite verified `evidence_ids` from `evidence_ledger`.
5. Include clear limitations (e.g., purchase invoices != COGS/net profit; unreceived settlements remain NULL) and concise methodology definitions for metrics queried.
Return JSON matching ReportContentDraft."""


def decide_pdf_report(
    *,
    intent: IntentDecision,
    plan: AnalyticalPlan,
    tasks: list[SQLTaskArtifact],
    ledger: EvidenceLedger,
    report_auto_generation: bool = True,
    max_display_rows: int = 30,
) -> ReportDecision:
    """Determine deterministically + semantically whether to generate a PDF attachment."""
    executed = [t for t in tasks if t.status == "executed"]
    if not executed:
        return ReportDecision(
            should_generate_pdf=False,
            explicit_request=intent.wants_pdf_report,
            reasons=["No executed analytical datasets available for PDF reporting."],
            report_title=plan.plan_summary or "RestroMind AI Analytics Report",
        )

    reasons: list[str] = []
    explicit = intent.wants_pdf_report or intent.intent_type == "report_request"
    if explicit:
        reasons.append("User explicitly requested a PDF/detailed report.")

    if report_auto_generation:
        if len(executed) >= 2:
            reasons.append(f"Executed {len(executed)} complementary analytical queries.")
        if plan.recommended_pdf_report:
            reasons.append("Analytics plan identified multi-faceted executive comparison depth.")
        if len(intent.comparisons) >= 1 and ledger.row_count_total >= 8:
            reasons.append("Comparative multi-entity/period analysis across >= 8 rows.")
        if ledger.row_count_total > max_display_rows:
            reasons.append(
                f"Returned {ledger.row_count_total} total rows exceeding Telegram inline display cap ({max_display_rows})."
            )
        # Check multi-metric cross-outlet table (e.g. >= 3 metric columns across >= 6 rows)
        for ds in ledger.dataset_summaries:
            cols = ds.get("columns", [])
            if len(cols) >= 4 and int(ds.get("row_count", 0)) >= 6:
                reasons.append("Multi-dimensional multi-column dataset well-suited for tabular & chart PDF layout.")
                break

    should_build = explicit or (report_auto_generation and len(reasons) > 0)
    date_ranges = sorted({ds["date_range"] for ds in ledger.dataset_summaries if ds.get("date_range")})
    period_str = "; ".join(date_ranges) if date_ranges else (intent.time_scope or "Selected Period")
    title = plan.plan_summary.strip().rstrip(".") or f"RestroMind AI Analysis — {intent.resolved_question[:65]}"

    return ReportDecision(
        should_generate_pdf=should_build,
        explicit_request=explicit,
        reasons=reasons if should_build else ["Concise single-lookup question suited for direct Telegram reply."],
        report_title=title[:120],
        reporting_period=period_str,
    )


class ReportContentAgent:
    """Authors structured executive PDF content & verified chart configs via Gemini LLM."""

    def __init__(self, provider: LLMProvider) -> None:
        self._provider = provider

    def run(
        self,
        *,
        intent: IntentDecision,
        decision: ReportDecision,
        tasks: list[SQLTaskArtifact],
        ledger: EvidenceLedger,
        insights: InsightReport,
    ) -> tuple[ReportContentDraft, TokenUsage, list[str]]:
        payload = {
            "resolved_question": intent.resolved_question,
            "suggested_title": decision.report_title,
            "reporting_period": decision.reporting_period,
            "report_reasons": decision.reasons,
            "evidence_ledger": [e.model_dump(mode="json") for e in ledger.items],
            "dataset_summaries": [
                {
                    "task_id": ds["task_id"],
                    "purpose": ds["purpose"],
                    "tables": ds["tables"],
                    "date_range": ds["date_range"],
                    "columns": ds["columns"],
                    "row_count": ds["row_count"],
                    "preview_rows": ds["preview_rows"][:12],
                }
                for ds in ledger.dataset_summaries
            ],
            "insights": insights.model_dump(mode="json"),
        }
        messages = [
            LLMMessage(role="system", content=_REPORT_CONTENT_SYSTEM_PROMPT),
            LLMMessage(role="user", content=json.dumps(payload, separators=(",", ":"))),
        ]
        try:
            draft, resp = self._provider.generate_structured(messages, ReportContentDraft)
        except ProviderError as exc:
            raise ReportContentError(f"Report content generation failed: {exc}") from exc

        cleaned, notes = validate_report_citations(draft, ledger, tasks)
        return cleaned, resp.usage, notes
