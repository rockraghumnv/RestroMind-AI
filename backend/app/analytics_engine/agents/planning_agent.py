"""Agent 2: Dynamic Analytics Planning Agent powered by Gemini LLM."""

from __future__ import annotations

import json

from ..context.schema_catalog import SchemaCatalog
from ..providers.base import LLMMessage, LLMProvider, ProviderError, TokenUsage
from .exceptions import PlanningError
from .models import AnalyticalPlan, IntentDecision

_PLANNER_SYSTEM_PROMPT = """You are Agent 2 (Analytics Planning Agent) for RestroMind AI.
Decompose the user's resolved analytics question into an optimal, minimal set of focused PostgreSQL query tasks (`AnalyticsTaskSpec`) grounded in the available database domains.

Guidelines:
1. Simple questions -> 1 focused task (`requires_multi_query=false`). Example: "Total net sales by outlet in October 2026" or "Unpaid catering invoices" -> 1 task.
2. Multi-fact comparisons at one grain (e.g., net sales + purchases + petty cash by outlet for one month) can use 1 task when one clean multi-CTE query suffices, OR split into 2-4 focused tasks when periods, granularities, or analytical depth differ cleanly (e.g. comparing monthly sales + monthly channel breakdown + vendor payables aging, OR root-cause questions like "identify declined outlets from Oct to Nov and check if driven by channels or purchases").
3. Maximum 4 tasks per plan (respect API and latency efficiency; avoid redundant duplicate queries).
4. Write each `sub_question` clearly in plain analytical English including explicit date windows, dimensions, and metrics so Stage 1+2 context retrieval & SQL generation execute accurately.
5. Never suggest querying restricted table `tenants`. Never confuse `daily_sales` revenue with `aggregator_payouts` settlements or `bank_statement_transactions` deposits, and never compute "net profit" from sales minus purchases/petty cash alone.
6. Set `recommended_pdf_report=true` when the request involves explicit comparison across periods/multiple outlets + drivers, 2+ query tasks, or executive reporting depth. Keep `false` for straightforward single-metric lookups.
7. If `gap_feedback` is provided from Result Evaluation, generate ONLY the targeted supplementary task(s) needed to fill the missing data gap.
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
