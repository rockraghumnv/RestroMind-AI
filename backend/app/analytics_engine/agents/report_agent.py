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
Prepare an executive PDF report outline using ONLY verified datasets and findings.

Rules:
1. Do NOT invent metrics, tables, or chart data.
2. Use 100% PLAIN BUSINESS ENGLISH suitable for a non-technical restaurant owner. NEVER mention database table names, column names (e.g. payout_expected, net_sales, outstanding_amount), SQL queries, or internal IDs (t1, E1).
3. Keep sections crisp and focused solely on what the user asked.
4. For `chart_recommendations`, pick 1-2 helpful charts where `source_task_id`, `label_column`, and `value_columns` match exact keys from `dataset_summaries`, while keeping `title` and `y_axis_label` in plain business English (e.g. "Zomato Sales vs Payouts", "Amount (INR)").
5. State business caveats cleanly (e.g., pending settlements not yet received are shown as pending rather than zero; gross sales/purchases alone do not measure net profit).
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
        if ledger.row_count_total > max_display_rows:
            reasons.append(
                f"Returned {ledger.row_count_total} records exceeding concise chat display limit ({max_display_rows})."
            )
        elif plan.recommended_pdf_report and ledger.row_count_total >= 8:
            reasons.append("Comprehensive multi-entity comparison suited for a formatted PDF report.")
        else:
            # Multi-metric cross-outlet matrix (e.g. >= 4 columns across >= 6 rows)
            for ds in ledger.dataset_summaries:
                cols = ds.get("columns", [])
                if len(cols) >= 4 and int(ds.get("row_count", 0)) >= 6:
                    reasons.append("Multi-metric breakdown table best presented in PDF with charts.")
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
