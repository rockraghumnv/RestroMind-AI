"""Agent 2: Dynamic Analytics Planning Agent powered by Gemini LLM."""

from __future__ import annotations

import json

from ..context.schema_catalog import SchemaCatalog
from ..providers.base import LLMMessage, LLMProvider, ProviderError, TokenUsage
from .exceptions import PlanningError
from .models import AnalyticalPlan, IntentDecision

_PLANNER_SYSTEM_PROMPT = """You are Agent 2 (Analytics Planning Agent) for RestroMind AI.
Decompose the resolved question into the minimal set of focused query tasks (`AnalyticsTaskSpec`, max 3) needed to answer strictly what the user asked.

Guidelines:
1. Simple lookups/rankings (e.g., "Which outlet did best in November 2026?" or "Total net sales by outlet in October 2026") -> 1 focused task (`requires_multi_query=false`, `recommended_pdf_report=false`).
2. Cross-grain comparisons (e.g., "How much did Zomato pay us in October 2026, and does it match our Zomato sales?") -> 2 focused tasks ONLY: (t1) Zomato payout expected, received, pending/short count in October 2026, (t2) Zomato net sales in October 2026. Keep `recommended_pdf_report=false` unless the user requested a PDF or detailed multi-outlet breakdown.
3. Vendor unpaid/owe questions ("Which vendors haven't we paid, and how much do we owe them?"): unless the user specifically asks for branch-by-branch bills or overdue aging, plan 1 clear task phrased EXACTLY with `"as of the latest snapshot right now"` (NEVER insert a guessed future or month-end date like `"December 31, 2026"`), showing vendor name and total amount owed, sorted highest owed first (include overdue breakdown only if the user asked for overdue/aging).
4. Keep `sub_question` explicit with exact month/year and metrics. Never add unrequested domains (e.g. do not query purchases on a payout vs sales question).
5. Write `plan_summary` and `clarification_question` in plain business English — NEVER mention database table names, column names, or SQL keywords.
6. Set `recommended_pdf_report=true` ONLY when `wants_pdf_report=true` or the user asks for an executive multi-outlet/multi-period comparison across many items.
Return JSON matching AnalyticalPlan."""


def _compact_domain_summary(catalog: SchemaCatalog) -> list[dict[str, str]]:
    return [
        {
            "table": t.name,
            "domain": t.domain,
            "grain": t.grain_description,
        }
        for t in catalog.get_queryable_tables().values()
    ]


class AnalyticsPlanningAgent:
    """Decomposes simple or complex analytics requests into focused SQL task specs."""

    def __init__(self, provider: LLMProvider, catalog: SchemaCatalog) -> None:
        self._provider = provider
        self._domain_summary = _compact_domain_summary(catalog)

    def run(
        self,
        *,
        intent: IntentDecision,
        gap_feedback: list[str] | None = None,
        existing_task_summaries: list[dict[str, str]] | None = None,
    ) -> tuple[AnalyticalPlan, TokenUsage, dict[str, str]]:
        payload = {
            "resolved_question": intent.resolved_question,
            "intent_type": intent.intent_type,
            "requested_metrics": intent.requested_metrics,
            "dimensions": intent.dimensions,
            "time_scope": intent.time_scope,
            "filters": intent.filters,
            "comparisons": intent.comparisons,
            "wants_pdf_report": intent.wants_pdf_report,
            "available_tables_summary": self._domain_summary,
        }
        if gap_feedback:
            payload["gap_feedback"] = gap_feedback
        if existing_task_summaries:
            payload["already_executed_tasks"] = existing_task_summaries

        messages = [
            LLMMessage(role="system", content=_PLANNER_SYSTEM_PROMPT),
            LLMMessage(role="user", content=json.dumps(payload, separators=(",", ":"))),
        ]
        try:
            plan, resp = self._provider.generate_structured(messages, AnalyticalPlan)
        except ProviderError as exc:
            raise PlanningError(f"Analytics planning failed: {exc}") from exc

        # Ensure at most 4 tasks to bound execution cleanly on free tier
        if len(plan.tasks) > 4:
            plan = plan.model_copy(update={"tasks": plan.tasks[:4]})

        meta = {
            "agent": "analytics_planning_agent",
            "model_name": resp.model_name,
            "provider_name": resp.provider_name,
        }
        return plan, resp.usage, meta
