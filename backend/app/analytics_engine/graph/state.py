"""Typed shared LangGraph state definition."""

from __future__ import annotations

from typing import Any, TypedDict


class AgentGraphState(TypedDict, total=False):
    """Shared state passed and updated across all LangGraph StateGraph nodes."""

    # Request & trusted identity metadata (set server-side only)
    request_id: str
    original_message: str
    trusted_tenant_id: str
    tenant_label: str
    telegram_user_id: int
    telegram_chat_id: int

    # Conversation memory persisted across turns in checkpoint
    conversation_history: list[dict[str, Any]]
    last_resolved_question: str | None
    prior_sql_tasks: list[dict[str, Any]]

    # Intent & dynamic planning
    intent: dict[str, Any] | None
    route_decision: str
    analytical_plan: dict[str, Any] | None
    is_replan_pass: bool

    # Per-turn SQL lifecycle & evidence grounding
    sql_tasks: list[dict[str, Any]]
    evidence_ledger: dict[str, Any] | None
    result_gap_decision: dict[str, Any] | None
    insights: dict[str, Any] | None

    # Answer composition & reporting
    report_decision: dict[str, Any] | None
    answer_draft: dict[str, Any] | None
    final_response: str
    suggested_follow_ups: list[str]
    report_content: dict[str, Any] | None
    report_artifact: dict[str, Any] | None

    # Clarification, warnings, loop safety & observability
    clarification_message: str | None
    clarification_options: list[str]
    warnings: list[str]
    errors: list[str]
    quota_exhausted: bool
    repair_attempts: int
    max_repair_attempts: int
    replan_attempts: int
    max_replan_attempts: int
    execution_metrics: dict[str, Any]
