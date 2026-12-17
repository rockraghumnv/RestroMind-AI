"""Agent 7: Hybrid Result Evaluation Agent (Python completeness checks + optional LLM gap review)."""

from __future__ import annotations

import json
import logging

from ..providers.base import LLMMessage, LLMProvider, ProviderError, TokenUsage
from .evidence import build_evidence_ledger
from .models import AnalyticalPlan, EvidenceLedger, ResultGapDecision, SQLTaskArtifact

logger = logging.getLogger(__name__)

_EVALUATOR_SYSTEM_PROMPT = """You are Agent 7 (Result Evaluation Agent) for RestroMind AI.
Evaluate whether the executed query results sufficiently answer the user's question when a task failed or returned zero rows.
Rules:
1. Only request a follow-up query (`is_sufficient=false`) if a failed task needs an alternative framing or an empty result came from an overly narrow filter.
2. NEVER request extra queries on unrelated topics (for example, do not request purchase invoices when asked about Zomato payouts vs sales).
3. Maximum 1 follow-up sub_question. Use plain business English (no SQL/table/column names).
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

        # Only invoke optional LLM gap review if a task failed or unexpectedly returned 0 rows.
        # When all planned SQL tasks executed cleanly with rows, skip extra gap LLM calls for speed.
        should_call_llm = (
            allow_llm_gap_check
            and self._provider is not None
            and replan_attempts < max_replan_attempts
            and (
                len(failed_tasks) > 0
                or (
                    len(executed_tasks) > 0
                    and all(int((t.execution_result or {}).get("row_count", 0)) == 0 for t in executed_tasks)
                )
            )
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
