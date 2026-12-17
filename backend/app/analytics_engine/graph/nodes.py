"""Specialist node implementations for the RestroMind AI LangGraph workflow."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
import logging
import time
from typing import Any
import uuid

from ..agents import (
    AgentRuntimeConfig,
    AnalyticalPlan,
    AnalyticsInsightAgent,
    AnalyticsPlanningAgent,
    AnalyticsTaskSpec,
    AnswerGenerationAgent,
    ConversationIntentAgent,
    ConversationTurn,
    DatabaseContextAgent,
    EvidenceLedger,
    InsightReport,
    IntentDecision,
    ProviderRegistry,
    ReportContentAgent,
    ReportContentDraft,
    ReportDecision,
    ResultEvaluationAgent,
    SQLExecutionAgent,
    SQLGenerationAgent,
    SQLRepairAgent,
    SQLTaskArtifact,
    SQLValidationAgent,
    decide_pdf_report,
)
from ..context import ContextBuilder
from ..execution import ExecutionConfig, ReadOnlyPostgreSQLExecutor, SQLAstValidator
from ..generation.local_cache import SchemaVersionLocalCache
from ..providers.base import ProviderError, ProviderQuotaExhaustedError, TokenUsage
from ...reporting import PDFReportService
from .models import AnalyticsChatResponse
from .state import AgentGraphState

logger = logging.getLogger(__name__)

ProgressCallback = Callable[[str], Awaitable[None]]
_PROGRESS_CALLBACKS: dict[str, ProgressCallback] = {}


def register_progress_callback(request_id: str, cb: ProgressCallback | None) -> None:
    if cb is not None and request_id:
        _PROGRESS_CALLBACKS[request_id] = cb


def unregister_progress_callback(request_id: str) -> None:
    _PROGRESS_CALLBACKS.pop(request_id, None)


async def _emit_progress(state: AgentGraphState, message: str) -> None:
    req_id = state.get("request_id") or ""
    cb = _PROGRESS_CALLBACKS.get(req_id)
    if cb is not None:
        try:
            await cb(message)
        except Exception:
            pass


def is_quota_error(exc: BaseException | None) -> bool:
    """Detect wrapped or direct ProviderQuotaExhaustedError cleanly."""
    seen: set[int] = set()
    cur: BaseException | None = exc
    while cur is not None and id(cur) not in seen:
        seen.add(id(cur))
        if isinstance(cur, ProviderQuotaExhaustedError):
            return True
        if isinstance(cur, ProviderError) and "quota" in str(cur).lower() and not cur.retriable:
            return True
        cur = cur.__cause__ or getattr(cur, "cause", None) or cur.__context__
    return False


def _record_agent_usage(
    metrics: dict[str, Any],
    *,
    agent_name: str,
    model_name: str,
    usage: TokenUsage | None,
    duration_ms: float | None = None,
) -> dict[str, Any]:
    updated = dict(metrics or {})
    calls = list(updated.get("agent_calls", []))
    u = usage or TokenUsage()
    calls.append(
        {
            "agent": agent_name,
            "model": model_name,
            "prompt_tokens": u.prompt_tokens,
            "completion_tokens": u.completion_tokens,
            "thinking_tokens": u.thinking_tokens,
            "total_tokens": u.total_tokens,
            "duration_ms": round(duration_ms, 2) if duration_ms is not None else None,
        }
    )
    updated["agent_calls"] = calls
    updated["total_llm_calls"] = len(calls)
    updated["total_tokens"] = sum(c["total_tokens"] for c in calls)
    return updated


def _append_history(
    existing_history: list[dict[str, Any]] | None,
    *,
    user_msg: str,
    assistant_msg: str,
    intent_type: str | None = None,
    resolved_question: str | None = None,
    max_turns: int = 12,
) -> list[dict[str, Any]]:
    hist = list(existing_history or [])
    hist.append(
        ConversationTurn(
            role="user",
            content=user_msg,
            intent_type=intent_type,
            resolved_question=resolved_question,
        ).model_dump(mode="json")
    )
    hist.append(
        ConversationTurn(
            role="assistant",
            content=assistant_msg[:1200],
            intent_type=intent_type,
            resolved_question=resolved_question,
        ).model_dump(mode="json")
    )
    return hist[-max_turns:]


class GraphWorkflowDeps:
    """Shared dependencies injected cleanly into LangGraph workflow nodes."""

    def __init__(
        self,
        *,
        runtime_config: AgentRuntimeConfig,
        registry: ProviderRegistry,
        context_builder: ContextBuilder,
        validator: SQLAstValidator,
        executor: ReadOnlyPostgreSQLExecutor,
        report_service: PDFReportService,
        execution_config: ExecutionConfig | None = None,
        local_cache: SchemaVersionLocalCache | None = None,
    ) -> None:
        self.runtime_config = runtime_config
        self.registry = registry
        self.context_builder = context_builder
        self.validator = validator
        self.executor = executor
        self.report_service = report_service
        self.execution_config = execution_config or executor.config
        self.local_cache = local_cache or SchemaVersionLocalCache()

        # Specialist agents reusing shared Stage 1-3 components
        self.intent_agent = ConversationIntentAgent(registry.get("intent"))
        self.planning_agent = AnalyticsPlanningAgent(
            registry.get("planner"),
            context_builder.catalog,
        )
        self.context_agent = DatabaseContextAgent(
            context_builder=context_builder,
            context_provider=registry.get("sql"),
            local_cache=self.local_cache,
        )
        self.sql_gen_agent = SQLGenerationAgent(registry.get("sql"))
        self.sql_val_agent = SQLValidationAgent(validator, self.execution_config)
        self.sql_exec_agent = SQLExecutionAgent(executor)
        self.sql_repair_agent = SQLRepairAgent(registry.get("sql"))
        self.result_eval_agent = ResultEvaluationAgent(registry.get("analyst"))
        self.insight_agent = AnalyticsInsightAgent(registry.get("analyst"))
        self.answer_agent = AnswerGenerationAgent(registry.get("answer"))
        self.report_content_agent = ReportContentAgent(registry.get("report"))


class AnalyticsGraphNodes:
    """LangGraph async node handlers delegating blocking SDK/DB/PDF calls to worker threads."""

    def __init__(self, deps: GraphWorkflowDeps) -> None:
        self._d = deps

    async def authenticate_context(self, state: AgentGraphState) -> dict[str, Any]:
        """Validate trusted server-resolved tenant_id and reset per-turn transient fields."""
        raw_tid = (state.get("trusted_tenant_id") or "").strip()
        try:
            uuid.UUID(raw_tid)
        except ValueError:
            return {
                "route_decision": "error",
                "errors": ["Trusted tenant context is invalid or missing."],
            }

        return {
            "route_decision": "intent",
            "intent": None,
            "analytical_plan": None,
            "is_replan_pass": False,
            "sql_tasks": [],
            "result_gap_decision": None,
            "report_decision": None,
            "answer_draft": None,
            "report_content": None,
            "report_artifact": None,
            "final_response": "",
            "suggested_follow_ups": [],
            "clarification_message": None,
            "clarification_options": [],
            "warnings": [],
            "errors": [],
            "quota_exhausted": False,
            "repair_attempts": 0,
            "max_repair_attempts": int(state.get("max_repair_attempts") or 2),
            "replan_attempts": 0,
            "max_replan_attempts": int(state.get("max_replan_attempts") or 1),
            "execution_metrics": {
                "request_id": state.get("request_id", ""),
                "started_at_utc": datetime.now(UTC).isoformat(),
                "agent_calls": [],
                "total_llm_calls": 0,
                "total_tokens": 0,
            },
        }

    async def conversation_intent(self, state: AgentGraphState) -> dict[str, Any]:
        """Run Agent 1 (Conversation & Intent Agent)."""
        history = [
            ConversationTurn.model_validate(t)
            for t in (state.get("conversation_history") or [])
        ]
        prior_tasks = state.get("prior_sql_tasks") or []
        has_prior_data = any(t.get("status") == "executed" for t in prior_tasks) and bool(
            state.get("evidence_ledger")
        )
        await _emit_progress(state, "Understanding your question...")
        t0 = time.perf_counter()
        try:
            decision, usage, meta = await asyncio.to_thread(
                self._d.intent_agent.run,
                user_message=state["original_message"],
                history=history,
                has_prior_verified_data=has_prior_data,
                last_resolved_question=state.get("last_resolved_question"),
            )
        except Exception as exc:
            return self._handle_exception(state, "conversation_intent", exc)

        metrics = _record_agent_usage(
            state.get("execution_metrics", {}),
            agent_name="conversation_intent",
            model_name=meta["model_name"],
            usage=usage,
            duration_ms=(time.perf_counter() - t0) * 1000,
        )

        if decision.needs_clarification:
            route = "clarification"
        elif decision.intent_type in {"out_of_scope", "greeting"} or not decision.is_supported_analytics:
            route = "scope"
        elif decision.reuse_previous_results_for_report and has_prior_data:
            route = "reuse_report"
        else:
            route = "analytics"

        return {
            "intent": decision.model_dump(mode="json"),
            "route_decision": route,
            "clarification_message": decision.clarification_question,
            "execution_metrics": metrics,
        }

    async def analytics_planning(self, state: AgentGraphState) -> dict[str, Any]:
        """Run Agent 2 (Dynamic Analytics Planning Agent)."""
        intent = IntentDecision.model_validate(state["intent"])
        is_replan = bool(state.get("is_replan_pass"))
        existing_tasks = [SQLTaskArtifact.model_validate(t) for t in (state.get("sql_tasks") or [])]

        gap_feedback = None
        existing_summaries = None
        if is_replan and state.get("result_gap_decision"):
            gap = state["result_gap_decision"]
            gap_feedback = list(gap.get("followup_sub_questions", [])) + list(gap.get("quality_flags", []))
            existing_summaries = [
                {"task_id": t.task_id, "purpose": t.purpose, "status": t.status}
                for t in existing_tasks
            ]

        t0 = time.perf_counter()
        try:
            plan, usage, meta = await asyncio.to_thread(
                self._d.planning_agent.run,
                intent=intent,
                gap_feedback=gap_feedback,
                existing_task_summaries=existing_summaries,
            )
        except Exception as exc:
            return self._handle_exception(state, "analytics_planning", exc)

        metrics = _record_agent_usage(
            state.get("execution_metrics", {}),
            agent_name="analytics_planning",
            model_name=meta["model_name"],
            usage=usage,
            duration_ms=(time.perf_counter() - t0) * 1000,
        )

        if plan.blocking_ambiguities and not is_replan:
            return {
                "analytical_plan": plan.model_dump(mode="json"),
                "route_decision": "clarification",
                "clarification_message": plan.clarification_question or "; ".join(plan.blocking_ambiguities),
                "execution_metrics": metrics,
            }

        planned_specs = list(plan.tasks)
        if not planned_specs and not is_replan:
            planned_specs = [
                AnalyticsTaskSpec(
                    task_id="t1",
                    sub_question=intent.resolved_question,
                    purpose="Primary analytics query",
                )
            ]

        if is_replan:
            next_idx = len(existing_tasks) + 1
            merged_tasks = list(existing_tasks)
            for spec in planned_specs[:2]:
                merged_tasks.append(
                    SQLTaskArtifact(
                        task_id=f"t{next_idx}",
                        sub_question=spec.sub_question,
                        purpose=spec.purpose,
                        status="pending",
                    )
                )
                next_idx += 1
            replan_count = int(state.get("replan_attempts", 0)) + 1
        else:
            merged_tasks = [
                SQLTaskArtifact(
                    task_id=spec.task_id,
                    sub_question=spec.sub_question,
                    purpose=spec.purpose,
                    status="pending",
                )
                for spec in planned_specs
            ]
            replan_count = int(state.get("replan_attempts", 0))

        return {
            "analytical_plan": plan.model_dump(mode="json"),
            "sql_tasks": [t.model_dump(mode="json") for t in merged_tasks],
            "replan_attempts": replan_count,
            "is_replan_pass": False,
            "route_decision": "context",
            "execution_metrics": metrics,
        }

    async def database_context(self, state: AgentGraphState) -> dict[str, Any]:
        """Run Agent 3 (Stage 1 ContextBuilder + local cache + optional LLM fallback)."""
        tasks = [SQLTaskArtifact.model_validate(t) for t in (state.get("sql_tasks") or [])]
        metrics = dict(state.get("execution_metrics", {}))
        updated_tasks: list[SQLTaskArtifact] = []
        clarification_msgs: list[str] = []
        clarification_opts: list[str] = []

        for task in tasks:
            if task.status != "pending":
                updated_tasks.append(task)
                continue
            spec = AnalyticsTaskSpec(
                task_id=task.task_id,
                sub_question=task.sub_question,
                purpose=task.purpose,
            )
            t0 = time.perf_counter()
            try:
                artifact, _qa, analyzed_ctx, llm_usage = await asyncio.to_thread(
                    self._d.context_agent.prepare_task_context,
                    spec,
                )
            except Exception as exc:
                return self._handle_exception(state, "database_context", exc)

            if llm_usage is not None:
                metrics = _record_agent_usage(
                    metrics,
                    agent_name="context_analyzer_fallback",
                    model_name=self._d.runtime_config.sql_model,
                    usage=llm_usage,
                    duration_ms=(time.perf_counter() - t0) * 1000,
                )
            if artifact.status == "clarification_required":
                for amb in analyzed_ctx.blocking_ambiguities:
                    clarification_msgs.append(amb.message)
                    clarification_opts.extend(amb.clarification_options)
            updated_tasks.append(artifact)

        has_ready = any(t.status in {"context_ready", "sql_generated", "validated", "executed"} for t in updated_tasks)
        all_clarify = not has_ready and any(t.status == "clarification_required" for t in updated_tasks)

        return {
            "sql_tasks": [t.model_dump(mode="json") for t in updated_tasks],
            "route_decision": "clarification" if all_clarify else "sql_generation",
            "clarification_message": "; ".join(dict.fromkeys(clarification_msgs)) if all_clarify else None,
            "clarification_options": list(dict.fromkeys(clarification_opts)) if all_clarify else [],
            "execution_metrics": metrics,
        }

    async def sql_generation(self, state: AgentGraphState) -> dict[str, Any]:
        """Run Agent 4 (Stage 2 SQLGenerator across context-ready tasks)."""
        tasks = [SQLTaskArtifact.model_validate(t) for t in (state.get("sql_tasks") or [])]
        t0 = time.perf_counter()
        try:
            updated_tasks, usages = await asyncio.to_thread(self._d.sql_gen_agent.run_batch, tasks)
        except Exception as exc:
            return self._handle_exception(state, "sql_generation", exc)

        metrics = dict(state.get("execution_metrics", {}))
        elapsed = (time.perf_counter() - t0) * 1000
        for u in usages:
            if u.total_tokens > 0:
                metrics = _record_agent_usage(
                    metrics,
                    agent_name="sql_generation",
                    model_name=self._d.runtime_config.sql_model,
                    usage=u,
                    duration_ms=elapsed / max(1, len(usages)),
                )

        return {
            "sql_tasks": [t.model_dump(mode="json") for t in updated_tasks],
            "execution_metrics": metrics,
        }

    async def sql_validation(self, state: AgentGraphState) -> dict[str, Any]:
        """Run Agent 5 (SQLGlot AST validator)."""
        tasks = [SQLTaskArtifact.model_validate(t) for t in (state.get("sql_tasks") or [])]
        updated = await asyncio.to_thread(self._d.sql_val_agent.run_batch, tasks)
        return {"sql_tasks": [t.model_dump(mode="json") for t in updated]}

    async def sql_repair(self, state: AgentGraphState) -> dict[str, Any]:
        """Repair failed SQL queries before routing back through SQLGlot validation."""
        tasks = [SQLTaskArtifact.model_validate(t) for t in (state.get("sql_tasks") or [])]
        metrics = dict(state.get("execution_metrics", {}))
        updated: list[SQLTaskArtifact] = []
        repaired_any = False

        for task in tasks:
            if task.status not in {"validation_failed", "execution_failed"}:
                updated.append(task)
                continue
            t0 = time.perf_counter()
            try:
                fixed, usage = await asyncio.to_thread(self._d.sql_repair_agent.repair_task, task)
                repaired_any = True
                metrics = _record_agent_usage(
                    metrics,
                    agent_name="sql_repair",
                    model_name=self._d.runtime_config.sql_model,
                    usage=usage,
                    duration_ms=(time.perf_counter() - t0) * 1000,
                )
                updated.append(fixed)
            except Exception as exc:
                if is_quota_error(exc):
                    return self._handle_exception(state, "sql_repair", exc)
                updated.append(
                    task.model_copy(
                        update={
                            "error_message": f"Repair attempt failed: {exc}",
                            "repair_attempts": task.repair_attempts + 1,
                        }
                    )
                )

        new_attempts = int(state.get("repair_attempts", 0)) + (1 if repaired_any else 1)
        return {
            "sql_tasks": [t.model_dump(mode="json") for t in updated],
            "repair_attempts": new_attempts,
            "execution_metrics": metrics,
        }

    async def readonly_execution(self, state: AgentGraphState) -> dict[str, Any]:
        """Run Agent 6 (ReadOnlyPostgreSQLExecutor)."""
        await _emit_progress(state, "Checking your restaurant numbers...")
        tasks = [SQLTaskArtifact.model_validate(t) for t in (state.get("sql_tasks") or [])]
        updated = await asyncio.to_thread(
            self._d.sql_exec_agent.run_batch,
            tasks,
            trusted_tenant_id=state["trusted_tenant_id"],
        )
        return {"sql_tasks": [t.model_dump(mode="json") for t in updated]}

    async def result_evaluation(self, state: AgentGraphState) -> dict[str, Any]:
        """Run Agent 7 (Python EvidenceLedger builder + completeness + optional gap check)."""
        intent = IntentDecision.model_validate(state["intent"])
        plan = AnalyticalPlan.model_validate(state["analytical_plan"])
        tasks = [SQLTaskArtifact.model_validate(t) for t in (state.get("sql_tasks") or [])]
        replan_attempts = int(state.get("replan_attempts", 0))
        max_replan = int(state.get("max_replan_attempts", 1))

        t0 = time.perf_counter()
        try:
            ledger, gap_decision, usage = await asyncio.to_thread(
                self._d.result_eval_agent.evaluate,
                resolved_question=intent.resolved_question,
                plan=plan,
                tasks=tasks,
                allow_llm_gap_check=True,
                replan_attempts=replan_attempts,
                max_replan_attempts=max_replan,
            )
        except Exception as exc:
            return self._handle_exception(state, "result_evaluation", exc)

        metrics = dict(state.get("execution_metrics", {}))
        if usage is not None:
            metrics = _record_agent_usage(
                metrics,
                agent_name="result_evaluation",
                model_name=self._d.runtime_config.analyst_model,
                usage=usage,
                duration_ms=(time.perf_counter() - t0) * 1000,
            )

        needs_replan = (
            not gap_decision.is_sufficient
            and bool(gap_decision.followup_sub_questions)
            and replan_attempts < max_replan
        )
        executed_count = sum(1 for t in tasks if t.status == "executed")
        projected_pdf = decide_pdf_report(
            intent=intent,
            plan=plan,
            tasks=tasks,
            ledger=ledger,
            report_auto_generation=self._d.runtime_config.report_auto_generation,
            max_display_rows=self._d.runtime_config.max_display_rows,
        )
        q_low = intent.resolved_question.lower()
        needs_deep_insight = (
            plan.requires_multi_query
            or projected_pdf.should_generate_pdf
            or ledger.row_count_total > 12
            or any(
                w in q_low
                for w in ("why", "explain", "reason", "cause", "decline", "compare", "match", "driver")
            )
        )
        next_route = (
            "error"
            if (executed_count == 0 and not needs_replan)
            else ("insight" if needs_deep_insight else "direct_answer")
        )
        return {
            "evidence_ledger": ledger.model_dump(mode="json"),
            "insights": None,
            "result_gap_decision": gap_decision.model_dump(mode="json"),
            "warnings": list(ledger.warnings),
            "is_replan_pass": needs_replan,
            "route_decision": next_route,
            "errors": (
                [t.error_message for t in tasks if t.error_message]
                if executed_count == 0 and not needs_replan
                else []
            ),
            "execution_metrics": metrics,
        }

    async def analytics_insight(self, state: AgentGraphState) -> dict[str, Any]:
        """Run Agent 8 (Gemini Analytics & Insight Agent)."""
        await _emit_progress(state, "Analyzing patterns and preparing insights...")
        intent = IntentDecision.model_validate(state["intent"])
        plan = AnalyticalPlan.model_validate(state["analytical_plan"])
        ledger = EvidenceLedger.model_validate(state["evidence_ledger"])

        t0 = time.perf_counter()
        try:
            insights, usage, notes = await asyncio.to_thread(
                self._d.insight_agent.run,
                resolved_question=intent.resolved_question,
                plan=plan,
                ledger=ledger,
            )
        except Exception as exc:
            return self._handle_exception(state, "analytics_insight", exc)

        metrics = _record_agent_usage(
            state.get("execution_metrics", {}),
            agent_name="analytics_insight",
            model_name=self._d.runtime_config.analyst_model,
            usage=usage,
            duration_ms=(time.perf_counter() - t0) * 1000,
        )
        warnings = list(dict.fromkeys([*(state.get("warnings") or []), *notes]))
        return {
            "insights": insights.model_dump(mode="json"),
            "warnings": warnings,
            "execution_metrics": metrics,
        }

    async def report_decision(self, state: AgentGraphState) -> dict[str, Any]:
        """Evaluate whether a PDF report should accompany the response."""
        intent = IntentDecision.model_validate(state["intent"])
        if state.get("route_decision") == "reuse_report":
            active_tasks_raw = state.get("prior_sql_tasks") or []
            plan = AnalyticalPlan(
                plan_summary=f"Detailed Report: {state.get('last_resolved_question') or intent.resolved_question}",
                requires_multi_query=len(active_tasks_raw) > 1,
                recommended_pdf_report=True,
            )
            intent_for_report = intent.model_copy(
                update={
                    "wants_pdf_report": True,
                    "resolved_question": state.get("last_resolved_question") or intent.resolved_question,
                }
            )
            tasks = [SQLTaskArtifact.model_validate(t) for t in active_tasks_raw]
            ledger = EvidenceLedger.model_validate(state["evidence_ledger"])
            decision = decide_pdf_report(
                intent=intent_for_report,
                plan=plan,
                tasks=tasks,
                ledger=ledger,
                report_auto_generation=True,
                max_display_rows=self._d.runtime_config.max_display_rows,
            )
            return {
                "intent": intent_for_report.model_dump(mode="json"),
                "analytical_plan": plan.model_dump(mode="json"),
                "sql_tasks": active_tasks_raw,
                "report_decision": decision.model_dump(mode="json"),
            }

        plan = AnalyticalPlan.model_validate(state["analytical_plan"])
        tasks = [SQLTaskArtifact.model_validate(t) for t in (state.get("sql_tasks") or [])]
        ledger = EvidenceLedger.model_validate(state["evidence_ledger"])
        decision = decide_pdf_report(
            intent=intent,
            plan=plan,
            tasks=tasks,
            ledger=ledger,
            report_auto_generation=self._d.runtime_config.report_auto_generation,
            max_display_rows=self._d.runtime_config.max_display_rows,
        )
        return {"report_decision": decision.model_dump(mode="json")}

    async def answer_generation(self, state: AgentGraphState) -> dict[str, Any]:
        """Run Agent 9 (Gemini Answer Generation Agent — NO pure-Python template fallback)."""
        await _emit_progress(state, "Writing your answer...")
        intent = IntentDecision.model_validate(state["intent"])
        history = [
            ConversationTurn.model_validate(t)
            for t in (state.get("conversation_history") or [])
        ]
        ledger = EvidenceLedger.model_validate(state["evidence_ledger"])
        insights = InsightReport.model_validate(state["insights"]) if state.get("insights") else None
        r_decision = ReportDecision.model_validate(state["report_decision"])

        t0 = time.perf_counter()
        try:
            draft, usage, notes = await asyncio.to_thread(
                self._d.answer_agent.run_analytics_answer,
                original_question=state["original_message"],
                intent=intent,
                history=history,
                ledger=ledger,
                insights=insights,
                report_decision=r_decision,
            )
        except Exception as exc:
            return self._handle_exception(state, "answer_generation", exc)

        metrics = _record_agent_usage(
            state.get("execution_metrics", {}),
            agent_name="answer_generation",
            model_name=self._d.runtime_config.answer_model,
            usage=usage,
            duration_ms=(time.perf_counter() - t0) * 1000,
        )
        warnings = list(dict.fromkeys([*(state.get("warnings") or []), *notes]))
        return {
            "answer_draft": draft.model_dump(mode="json"),
            "final_response": draft.response_markdown,
            "suggested_follow_ups": list(draft.suggested_follow_ups),
            "warnings": warnings,
            "execution_metrics": metrics,
        }

    async def report_content(self, state: AgentGraphState) -> dict[str, Any]:
        """Prepare structured narrative & verified chart specs for PDF generation via Gemini."""
        await _emit_progress(state, "Generating your PDF report...")
        intent = IntentDecision.model_validate(state["intent"])
        decision = ReportDecision.model_validate(state["report_decision"])
        tasks = [SQLTaskArtifact.model_validate(t) for t in (state.get("sql_tasks") or [])]
        ledger = EvidenceLedger.model_validate(state["evidence_ledger"])
        insights = (
            InsightReport.model_validate(state["insights"])
            if state.get("insights")
            else InsightReport(
                executive_overview=decision.report_title,
                findings=[],
                data_limitations=[],
                recommended_actions=[],
            )
        )

        t0 = time.perf_counter()
        try:
            content, usage, notes = await asyncio.to_thread(
                self._d.report_content_agent.run,
                intent=intent,
                decision=decision,
                tasks=tasks,
                ledger=ledger,
                insights=insights,
            )
        except Exception as exc:
            if is_quota_error(exc):
                return self._handle_exception(state, "report_content", exc)
            logger.warning("ReportContentAgent failed cleanly (skipping PDF, keeping text answer): %s", exc)
            return {
                "warnings": [*(state.get("warnings") or []), f"PDF generation skipped: {exc}"],
                "report_content": None,
            }

        metrics = _record_agent_usage(
            state.get("execution_metrics", {}),
            agent_name="report_content",
            model_name=self._d.runtime_config.report_model,
            usage=usage,
            duration_ms=(time.perf_counter() - t0) * 1000,
        )
        warnings = list(dict.fromkeys([*(state.get("warnings") or []), *notes]))
        return {
            "report_content": content.model_dump(mode="json"),
            "warnings": warnings,
            "execution_metrics": metrics,
        }

    async def pdf_builder(self, state: AgentGraphState) -> dict[str, Any]:
        """Build formatted PDF document cleanly in Python using Matplotlib + ReportLab."""
        raw_content = state.get("report_content")
        if not raw_content:
            return {"report_artifact": None}

        content_draft = ReportContentDraft.model_validate(raw_content)
        decision = ReportDecision.model_validate(state["report_decision"])
        tasks = [SQLTaskArtifact.model_validate(t) for t in (state.get("sql_tasks") or [])]
        ledger = EvidenceLedger.model_validate(state["evidence_ledger"])
        insights = (
            InsightReport.model_validate(state["insights"])
            if state.get("insights")
            else InsightReport(executive_overview=decision.report_title)
        )

        try:
            artifact = await asyncio.to_thread(
                self._d.report_service.build_from_analytics_artifacts,
                tenant_label=state.get("tenant_label") or "RestroMind Tenant",
                reporting_period=decision.reporting_period,
                content=content_draft,
                ledger=ledger,
                insights=insights,
                tasks=tasks,
            )
            return {"report_artifact": artifact.model_dump(mode="json")}
        except Exception as exc:
            logger.exception("PDF construction failed cleanly")
            return {
                "report_artifact": None,
                "warnings": [*(state.get("warnings") or []), f"Could not attach PDF file: {exc}"],
            }

    async def finalize_turn(self, state: AgentGraphState) -> dict[str, Any]:
        """Persist compact turn memory & prior executed tasks for follow-up & PDF export turns."""
        intent = IntentDecision.model_validate(state["intent"])
        hist = _append_history(
            state.get("conversation_history"),
            user_msg=state["original_message"],
            assistant_msg=state.get("final_response", ""),
            intent_type=intent.intent_type,
            resolved_question=intent.resolved_question,
        )
        tasks = state.get("sql_tasks") or []
        return {
            "conversation_history": hist,
            "last_resolved_question": intent.resolved_question,
            "prior_sql_tasks": tasks if any(t.get("status") == "executed" for t in tasks) else (state.get("prior_sql_tasks") or []),
            "route_decision": "done",
        }

    async def clarification_response(self, state: AgentGraphState) -> dict[str, Any]:
        """Compose a polite clarification prompt via AnswerGenerationAgent."""
        history = [ConversationTurn.model_validate(t) for t in (state.get("conversation_history") or [])]
        clar_q = state.get("clarification_message") or "Could you clarify which metric or date period you want?"
        opts = list(state.get("clarification_options") or [])
        try:
            draft, usage = await asyncio.to_thread(
                self._d.answer_agent.run_conversational_meta,
                mode="clarification",
                original_question=state["original_message"],
                history=history,
                clarification_question=clar_q,
                clarification_options=opts,
            )
            text = draft.response_markdown
            followups = draft.suggested_follow_ups
            metrics = _record_agent_usage(
                state.get("execution_metrics", {}),
                agent_name="answer_generation_clarification",
                model_name=self._d.runtime_config.answer_model,
                usage=usage,
            )
        except Exception as exc:
            if is_quota_error(exc):
                return self._handle_exception(state, "clarification_response", exc)
            text = clar_q + ("\n\nOptions:\n- " + "\n- ".join(opts) if opts else "")
            followups = opts[:3]
            metrics = dict(state.get("execution_metrics", {}))

        hist = _append_history(
            state.get("conversation_history"),
            user_msg=state["original_message"],
            assistant_msg=text,
            intent_type="clarification",
        )
        return {
            "final_response": text,
            "suggested_follow_ups": followups,
            "conversation_history": hist,
            "route_decision": "clarification_required",
            "execution_metrics": metrics,
        }

    async def scope_response(self, state: AgentGraphState) -> dict[str, Any]:
        """Respond conversationally via AnswerGenerationAgent to greetings or out-of-scope asks."""
        intent = IntentDecision.model_validate(state["intent"]) if state.get("intent") else None
        history = [ConversationTurn.model_validate(t) for t in (state.get("conversation_history") or [])]
        mode = "greeting" if (intent and intent.intent_type == "greeting") else "out_of_scope"
        try:
            draft, usage = await asyncio.to_thread(
                self._d.answer_agent.run_conversational_meta,
                mode=mode,
                original_question=state["original_message"],
                history=history,
            )
            text = draft.response_markdown
            followups = draft.suggested_follow_ups
            metrics = _record_agent_usage(
                state.get("execution_metrics", {}),
                agent_name="answer_generation_scope",
                model_name=self._d.runtime_config.answer_model,
                usage=usage,
            )
        except Exception as exc:
            if is_quota_error(exc):
                return self._handle_exception(state, "scope_response", exc)
            text = (
                "I'm RestroMind AI, your restaurant analytics assistant. Ask me about outlet sales, "
                "Swiggy/Zomato settlements, purchases, vendor payables, petty cash, catering, or bank statements."
            )
            followups = []
            metrics = dict(state.get("execution_metrics", {}))

        hist = _append_history(
            state.get("conversation_history"),
            user_msg=state["original_message"],
            assistant_msg=text,
            intent_type=mode,
        )
        return {
            "final_response": text,
            "suggested_follow_ups": followups,
            "conversation_history": hist,
            "route_decision": mode,
            "execution_metrics": metrics,
        }

    async def error_response(self, state: AgentGraphState) -> dict[str, Any]:
        """Safely report quota exhaustion or execution failure without leaking internal traces."""
        if state.get("quota_exhausted"):
            msg = (
                "Gemini Free Tier quota or rate limit is temporarily exhausted. "
                "Your conversation history is preserved — please wait a bit and resend your question."
            )
            route = "quota_exhausted"
        else:
            msg = (
                "I couldn't complete this query cleanly against PostgreSQL. "
                "Please rephrase with the metric, outlet, or date window you want, or run `/new` to reset context."
            )
            route = "error"

        return {
            "final_response": msg,
            "route_decision": route,
        }

    def _handle_exception(
        self,
        state: AgentGraphState,
        stage: str,
        exc: Exception,
    ) -> dict[str, Any]:
        quota = is_quota_error(exc)
        logger.warning("Graph node '%s' failed (quota_exhausted=%s): %s", stage, quota, exc)
        return {
            "quota_exhausted": quota,
            "route_decision": "error",
            "errors": [*(state.get("errors") or []), f"{stage}: {type(exc).__name__}"],
        }


def state_to_chat_response(state: AgentGraphState, *, thread_id: str) -> AnalyticsChatResponse:
    """Convert terminal LangGraph state to AnalyticsChatResponse."""
    rd = state.get("route_decision") or "success"
    if state.get("quota_exhausted") or rd == "quota_exhausted":
        status = "quota_exhausted"
    elif rd == "clarification_required":
        status = "clarification_required"
    elif rd in {"out_of_scope", "greeting", "scope"}:
        status = "out_of_scope"
    elif rd == "error" and not state.get("answer_draft"):
        status = "error"
    else:
        status = "success"

    artifact = state.get("report_artifact") or {}
    r_decision = state.get("report_decision") or {}
    return AnalyticsChatResponse(
        request_id=state.get("request_id", ""),
        thread_id=thread_id,
        status=status,
        response_text=state.get("final_response", ""),
        suggested_follow_ups=list(state.get("suggested_follow_ups") or []),
        pdf_path=artifact.get("pdf_path"),
        pdf_filename=artifact.get("filename"),
        report_title=r_decision.get("report_title"),
        warnings=list(state.get("warnings") or []),
        execution_metrics=dict(state.get("execution_metrics") or {}),
    )
