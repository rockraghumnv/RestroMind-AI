"""Agent 8: Analytics & Insight Agent powered by Gemini LLM."""

from __future__ import annotations

import json

from ..providers.base import LLMMessage, LLMProvider, ProviderError, TokenUsage
from .evidence import validate_insight_citations
from .exceptions import InsightGenerationError
from .models import AnalyticalPlan, EvidenceLedger, InsightReport

_INSIGHT_SYSTEM_PROMPT = """You are Agent 8 (Analytics & Insight Agent) for RestroMind AI.
Analyze the verified EvidenceLedger and summarize clear, factual business insights.

Rules:
1. Base EVERY number, percentage, ranking, or delta strictly on `evidence_ledger.items` and `dataset_summaries`. NEVER invent metrics or figures.
2. Link every `InsightFinding` to exact `evidence_ids`.
3. Write ALL `headline`, `detail`, `data_limitations`, and `recommended_actions` in plain everyday business English for a non-technical restaurant owner. NEVER mention database table names, column names (e.g. net_sales, payout_expected, outstanding_amount, bill_to_label), SQL keywords, or dataset IDs (T1, E1).
4. Financial fidelity:
   - Never add delivery partner payouts or bank deposits to POS net sales as revenue.
   - Never call sales minus purchases or petty cash "net profit".
   - Explain unreceived payouts cleanly as "pending / not yet received" rather than INR 0.
5. Keep findings focused strictly on what the user asked — skip unrelated filler.
Return JSON matching InsightReport."""


class AnalyticsInsightAgent:
    """Interprets grounded PostgreSQL EvidenceLedger data into structured InsightReport findings."""

    def __init__(self, provider: LLMProvider) -> None:
        self._provider = provider

    def run(
        self,
        *,
        resolved_question: str,
        plan: AnalyticalPlan,
        ledger: EvidenceLedger,
    ) -> tuple[InsightReport, TokenUsage, list[str]]:
        if not ledger.items and not ledger.dataset_summaries:
            raise InsightGenerationError("Cannot run insight analysis without verified dataset evidence.")

        compact_evidence = [
            item.model_dump(mode="json") for item in ledger.items[:30]
        ]
        compact_summaries = [
            {
                "task_id": ds["task_id"],
                "purpose": ds["purpose"],
                "date_range": ds["date_range"],
                "columns": ds["columns"],
                "row_count": ds["row_count"],
                "truncated_to_limit": ds["truncated_to_limit"],
                "preview_rows": ds["preview_rows"][:10],
            }
            for ds in ledger.dataset_summaries
        ]
        payload = {
            "resolved_question": resolved_question,
            "plan_summary": plan.plan_summary,
            "comparison_strategy": plan.comparison_strategy,
            "evidence_ledger": compact_evidence,
            "dataset_summaries": compact_summaries,
            "warnings": ledger.warnings,
        }
        messages = [
            LLMMessage(role="system", content=_INSIGHT_SYSTEM_PROMPT),
            LLMMessage(role="user", content=json.dumps(payload, separators=(",", ":"))),
        ]
        try:
            report, resp = self._provider.generate_structured(messages, InsightReport)
        except ProviderError as exc:
            raise InsightGenerationError(f"Insight generation failed: {exc}") from exc

        cleaned_report, validation_notes = validate_insight_citations(report, ledger)
        return cleaned_report, resp.usage, validation_notes
