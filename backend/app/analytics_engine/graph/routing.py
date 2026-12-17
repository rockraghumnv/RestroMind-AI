"""Conditional edge routing functions for the RestroMind AI StateGraph."""

from __future__ import annotations

from .state import AgentGraphState


def route_after_auth(state: AgentGraphState) -> str:
    if state.get("route_decision") == "error":
        return "error_response"
    return "conversation_intent"


def route_after_intent(state: AgentGraphState) -> str:
    if state.get("quota_exhausted") or state.get("route_decision") == "error":
        return "error_response"
    rd = state.get("route_decision")
    if rd == "clarification":
        return "clarification_response"
    if rd == "scope":
        return "scope_response"
    if rd == "reuse_report":
        return "report_decision"
    return "analytics_planning"


def route_after_planning(state: AgentGraphState) -> str:
    if state.get("quota_exhausted") or state.get("route_decision") == "error":
        return "error_response"
    if state.get("route_decision") == "clarification":
        return "clarification_response"
    return "database_context"


def route_after_context(state: AgentGraphState) -> str:
    if state.get("quota_exhausted") or state.get("route_decision") == "error":
        return "error_response"
    if state.get("route_decision") == "clarification":
        return "clarification_response"
    return "sql_generation"


def route_after_generation(state: AgentGraphState) -> str:
    if state.get("quota_exhausted") or state.get("route_decision") == "error":
        return "error_response"
    tasks = state.get("sql_tasks") or []
    if all(t.get("status") == "clarification_required" for t in tasks) and tasks:
        return "clarification_response"
    return "sql_validation"


def route_after_validation(state: AgentGraphState) -> str:
    if state.get("quota_exhausted"):
        return "error_response"
    tasks = state.get("sql_tasks") or []
    repair_attempts = int(state.get("repair_attempts", 0))
    max_repair = int(state.get("max_repair_attempts", 2))

    has_val_failed = any(t.get("status") == "validation_failed" for t in tasks)
    has_validated = any(t.get("status") == "validated" for t in tasks)

    if has_val_failed and repair_attempts < max_repair:
        return "sql_repair"
    if has_validated or any(t.get("status") == "executed" for t in tasks):
        return "readonly_execution"
    return "error_response"


def route_after_repair(state: AgentGraphState) -> str:
    if state.get("quota_exhausted") or state.get("route_decision") == "error":
        return "error_response"
    return "sql_validation"


def route_after_execution(state: AgentGraphState) -> str:
    tasks = state.get("sql_tasks") or []
    repair_attempts = int(state.get("repair_attempts", 0))
    max_repair = int(state.get("max_repair_attempts", 2))

    recoverable_fail = any(
        t.get("status") == "execution_failed"
        and not any(
            fatal in (t.get("error_message") or "").lower()
            for fatal in ("readonlyconfigurationerror", "connection refused", "could not connect")
        )
        for t in tasks
    )
    if recoverable_fail and repair_attempts < max_repair:
        return "sql_repair"
    return "result_evaluation"


def route_after_evaluation(state: AgentGraphState) -> str:
    if state.get("quota_exhausted") or state.get("route_decision") == "error":
        return "error_response"
    if state.get("is_replan_pass"):
        return "analytics_planning"
    if state.get("route_decision") == "direct_answer":
        return "report_decision"
    return "analytics_insight"


def route_after_insight(state: AgentGraphState) -> str:
    if state.get("quota_exhausted") or state.get("route_decision") == "error":
        return "error_response"
    return "report_decision"


def route_after_answer(state: AgentGraphState) -> str:
    if state.get("quota_exhausted") or state.get("route_decision") == "error":
        return "error_response"
    rd = state.get("report_decision") or {}
    if rd.get("should_generate_pdf"):
        return "report_content"
    return "finalize_turn"


def route_after_report_content(state: AgentGraphState) -> str:
    if state.get("quota_exhausted") or state.get("route_decision") == "error":
        return "error_response"
    if state.get("report_content"):
        return "pdf_builder"
    return "finalize_turn"
