"""Agent 7: Hybrid Result Evaluation Agent (Python completeness checks + optional LLM gap review)."""

from __future__ import annotations

import json
import logging

from ..providers.base import LLMMessage, LLMProvider, ProviderError, TokenUsage
from .evidence import build_evidence_ledger
from .models import AnalyticalPlan, EvidenceLedger, ResultGapDecision, SQLTaskArtifact

logger = logging.getLogger(__name__)

_EVALUATOR_SYSTEM_PROMPT = """You are Agent 7 (Result Evaluation Agent) for RestroMind AI.
Evaluate whether the executed PostgreSQL datasets sufficiently answer the user's question and analytical plan.
Rules:
1. Check if returned datasets contain the metrics/periods/dimensions required by the question.
2. Only request additional queries (`is_sufficient=false`) when a concrete analytical gap exists that a new query can fill (e.g., comparison period missing or primary driver query returned empty because a filter was too narrow).
3. Do NOT request redundant queries when 0 rows genuinely reflects no matching exceptions (e.g., 0 overdue invoices or 0 short payouts), or when data returned cleanly answers the question.
4. Maximum 2 follow-up sub_questions.
Return JSON matching ResultGapDecision."""


class ResultEvaluationAgent:
    """Evaluates executed datasets with deterministic Python verification + optional LLM gap check."""

    def __init__(self, provider: LLMProvider | None = None) -> None:
        self._provider = provider

    def evaluate(
        self,
        *,
        resolved_question: str,
        plan: AnalyticalPlan,
        tasks: list[SQLTaskArtifact],
        allow_llm_gap_check: bool = True,
        replan_attempts: int = 0,
        max_replan_attempts: int = 1,
    ) -> tuple[EvidenceLedger, ResultGapDecision, TokenUsage | None]:
        ledger = build_evidence_ledger(tasks)
        quality_flags: list[str] = []

        failed_tasks = [t for t in tasks if t.status in {"validation_failed", "execution_failed"}]
        executed_tasks = [t for t in tasks if t.status == "executed"]

        for ft in failed_tasks:
            quality_flags.append(f"Task {ft.task_id} failed: {ft.error_message}")
        for et in executed_tasks:
            res = et.execution_result or {}
            if res.get("truncated_to_limit"):
                quality_flags.append(
                    f"Task {et.task_id} reached 500-row cap; results may exclude lower-ranked records."
                )
            if int(res.get("row_count", 0)) == 0:
                quality_flags.append(f"Task {et.task_id} returned 0 rows.")

        # Trigger optional LLM gap evaluation only for multi-query/complex plans or partial failures
        should_call_llm = (
            allow_llm_gap_check
            and self._provider is not None
            and replan_attempts < max_replan_attempts
            and (len(failed_tasks) > 0 or plan.requires_multi_query or any(
                (t.execution_result or {}).get("row_count", 0) == 0 for t in executed_tasks
            ))
        )

        if not should_call_llm:
            summary = (
                f"Evaluated {len(executed_tasks)} executed task(s) cleanly with {ledger.row_count_total} total row(s)."
                if executed_tasks
                else "No analytical SQL tasks executed successfully."
            )
            return (
                ledger,
                ResultGapDecision(
                    is_sufficient=True,
                    summary=summary,
                    followup_sub_questions=[],
                    quality_flags=quality_flags,
                ),
                None,
            )

        eval_payload = {
            "resolved_question": resolved_question,
            "plan_summary": plan.plan_summary,
            "executed_task_summaries": ledger.dataset_summaries,
            "failed_tasks": [
                {"task_id": t.task_id, "purpose": t.purpose, "error": t.error_message}
                for t in failed_tasks
            ],
            "quality_flags": quality_flags,
        }
        messages = [
            LLMMessage(role="system", content=_EVALUATOR_SYSTEM_PROMPT),
            LLMMessage(role="user", content=json.dumps(eval_payload, separators=(",", ":"))),
        ]
        try:
            decision, resp = self._provider.generate_structured(messages, ResultGapDecision)
            merged_flags = list(dict.fromkeys([*quality_flags, *decision.quality_flags]))
            return (
                ledger,
                decision.model_copy(
                    update={
                        "quality_flags": merged_flags,
                        "followup_sub_questions": decision.followup_sub_questions[:2],
                    }
                ),
                resp.usage,
            )
        except ProviderError as exc:
            logger.warning("Optional ResultEvaluationAgent LLM gap check skipped due to provider error: %s", exc)
            return (
                ledger,
                ResultGapDecision(
                    is_sufficient=True,
                    summary="Python verification completed (LLM gap review skipped).",
                    quality_flags=quality_flags,
                ),
                None,
            )
