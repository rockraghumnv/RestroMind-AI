"""LangGraph StateGraph compilation & async analytics orchestration service."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph

from .models import AnalyticsChatRequest, AnalyticsChatResponse
from .nodes import (
    AnalyticsGraphNodes,
    GraphWorkflowDeps,
    register_progress_callback,
    state_to_chat_response,
    unregister_progress_callback,
)
from .routing import (
    route_after_answer,
    route_after_auth,
    route_after_context,
    route_after_evaluation,
    route_after_execution,
    route_after_insight,
    route_after_intent,
    route_after_planning,
    route_after_repair,
    route_after_report_content,
    route_after_validation,
    route_after_generation,
)
from .state import AgentGraphState


def build_analytics_graph(
    deps: GraphWorkflowDeps,
    *,
    checkpointer: BaseCheckpointSaver[Any] | None = None,
):
    """Assemble and compile the RestroMind AI multi-agent LangGraph StateGraph."""
    nodes = AnalyticsGraphNodes(deps)
    graph = StateGraph(AgentGraphState)

    graph.add_node("authenticate_context", nodes.authenticate_context)
    graph.add_node("conversation_intent", nodes.conversation_intent)
    graph.add_node("analytics_planning", nodes.analytics_planning)
    graph.add_node("database_context", nodes.database_context)
    graph.add_node("sql_generation", nodes.sql_generation)
    graph.add_node("sql_validation", nodes.sql_validation)
    graph.add_node("sql_repair", nodes.sql_repair)
    graph.add_node("readonly_execution", nodes.readonly_execution)
    graph.add_node("result_evaluation", nodes.result_evaluation)
    graph.add_node("analytics_insight", nodes.analytics_insight)
    graph.add_node("report_decision", nodes.report_decision)
    graph.add_node("answer_generation", nodes.answer_generation)
    graph.add_node("report_content", nodes.report_content)
    graph.add_node("pdf_builder", nodes.pdf_builder)
    graph.add_node("finalize_turn", nodes.finalize_turn)
    graph.add_node("clarification_response", nodes.clarification_response)
    graph.add_node("scope_response", nodes.scope_response)
    graph.add_node("error_response", nodes.error_response)

    graph.add_edge(START, "authenticate_context")
    graph.add_conditional_edges(
        "authenticate_context",
        route_after_auth,
        {
            "conversation_intent": "conversation_intent",
            "error_response": "error_response",
        },
    )
    graph.add_conditional_edges(
        "conversation_intent",
        route_after_intent,
        {
            "analytics_planning": "analytics_planning",
            "report_decision": "report_decision",
            "clarification_response": "clarification_response",
            "scope_response": "scope_response",
            "error_response": "error_response",
        },
    )
    graph.add_conditional_edges(
        "analytics_planning",
        route_after_planning,
        {
            "database_context": "database_context",
            "clarification_response": "clarification_response",
            "error_response": "error_response",
        },
    )
    graph.add_conditional_edges(
        "database_context",
        route_after_context,
        {
            "sql_generation": "sql_generation",
            "clarification_response": "clarification_response",
            "error_response": "error_response",
        },
    )
    graph.add_conditional_edges(
        "sql_generation",
        route_after_generation,
        {
            "sql_validation": "sql_validation",
            "clarification_response": "clarification_response",
            "error_response": "error_response",
        },
    )
    graph.add_conditional_edges(
        "sql_validation",
        route_after_validation,
        {
            "sql_repair": "sql_repair",
            "readonly_execution": "readonly_execution",
            "error_response": "error_response",
        },
    )
    graph.add_conditional_edges(
        "sql_repair",
        route_after_repair,
        {
            "sql_validation": "sql_validation",
            "error_response": "error_response",
        },
    )
    graph.add_conditional_edges(
        "readonly_execution",
        route_after_execution,
        {
            "sql_repair": "sql_repair",
            "result_evaluation": "result_evaluation",
        },
    )
    graph.add_conditional_edges(
        "result_evaluation",
        route_after_evaluation,
        {
            "analytics_planning": "analytics_planning",
            "analytics_insight": "analytics_insight",
            "report_decision": "report_decision",
            "error_response": "error_response",
        },
    )
    graph.add_conditional_edges(
        "analytics_insight",
        route_after_insight,
        {
            "report_decision": "report_decision",
            "error_response": "error_response",
        },
    )
    graph.add_edge("report_decision", "answer_generation")
    graph.add_conditional_edges(
        "answer_generation",
        route_after_answer,
        {
            "report_content": "report_content",
            "finalize_turn": "finalize_turn",
            "error_response": "error_response",
        },
    )
    graph.add_conditional_edges(
        "report_content",
        route_after_report_content,
        {
            "pdf_builder": "pdf_builder",
            "finalize_turn": "finalize_turn",
            "error_response": "error_response",
        },
    )
    graph.add_edge("pdf_builder", "finalize_turn")
    graph.add_edge("finalize_turn", END)
    graph.add_edge("clarification_response", END)
    graph.add_edge("scope_response", END)
    graph.add_edge("error_response", END)

    return graph.compile(checkpointer=checkpointer)


class AgenticAnalyticsOrchestrator:
    """Async entrypoint wrapping the compiled LangGraph workflow cleanly."""

    def __init__(
        self,
        *,
        deps: GraphWorkflowDeps,
        checkpointer: BaseCheckpointSaver[Any] | None = None,
    ) -> None:
        self._deps = deps
        self._graph = build_analytics_graph(deps, checkpointer=checkpointer)

    @property
    def compiled_graph(self):
        return self._graph

    async def handle_message(
        self,
        request: AnalyticsChatRequest,
        *,
        on_progress: Callable[[str], Awaitable[None]] | None = None,
    ) -> AnalyticsChatResponse:
        """Execute one conversational turn under thread checkpointing and recursion cap."""
        initial_input: AgentGraphState = {
            "request_id": request.request_id,
            "original_message": request.message,
            "trusted_tenant_id": request.trusted_tenant_id,
            "tenant_label": request.tenant_label,
            "telegram_user_id": request.telegram_user_id,
            "telegram_chat_id": request.telegram_chat_id,
        }
        run_config = {
            "configurable": {"thread_id": request.thread_id},
            "recursion_limit": self._deps.runtime_config.recursion_limit,
        }
        register_progress_callback(request.request_id, on_progress)
        try:
            final_state = await self._graph.ainvoke(initial_input, config=run_config)
        finally:
            unregister_progress_callback(request.request_id)
        return state_to_chat_response(final_state, thread_id=request.thread_id)
