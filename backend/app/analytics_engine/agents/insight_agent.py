"""Agent 8: Analytics & Insight Agent powered by Gemini LLM."""

from __future__ import annotations

import json

from ..providers.base import LLMMessage, LLMProvider, ProviderError, TokenUsage
from .evidence import validate_insight_citations
from .exceptions import InsightGenerationError
from .models import AnalyticalPlan, EvidenceLedger, InsightReport

_INSIGHT_SYSTEM_PROMPT = """You are Agent 8 (Analytics & Insight Agent) for RestroMind AI.
Analyze the verified PostgreSQL EvidenceLedger and dataset summaries to extract accurate, high-signal business insights.

Strict Analytical Rules:
1. Base EVERY number, percentage, ranking, increase, or decrease strictly on `evidence_ledger.items` and `dataset_summaries`. NEVER invent metrics or figures.
2. Link every `InsightFinding` to exact `evidence_ids` from `evidence_ledger.items`.
3. Never treat correlation as causation. When explaining contributing factors (e.g., channel shift or higher purchases), explicitly state what the data shows vs what remains unobserved.
4. Financial integrity rules:
   - Never add `aggregator_payouts` or `bank_statement_transactions.deposit_cr` to `daily_sales.net_sales` as additional sales revenue.
   - Never label `net_sales - purchase_invoices` or `net_sales - (purchases + petty_cash)` as "net profit" (COGS allocation, payroll, rent, utilities, and CK inter-unit transfers are not included unless explicitly queried).
   - Preserve NULL values (pending / not yet settled) cleanly rather than reporting them as INR 0.
   - Note Central Kitchen (CK) bulk purchases separately from retail dine-in outlets when relevant.
5. Highlight missing information, data truncations, unexecuted tasks, or limitations transparently.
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
            item.model_dump(mode="json") for item in ledger.items
        ]
        compact_summaries = [
            {
                "task_id": ds["task_id"],
                "purpose": ds["purpose"],
                "tables": ds["tables"],
                "date_range": ds["date_range"],
                "columns": ds["columns"],
                "row_count": ds["row_count"],
                "truncated_to_limit": ds["truncated_to_limit"],
                "preview_rows": ds["preview_rows"][:12],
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
