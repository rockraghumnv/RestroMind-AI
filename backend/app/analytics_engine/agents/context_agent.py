"""Agent 3: PostgreSQL Context Agent reusing Stage 1 ContextBuilder & Stage 2 ContextAnalyzer."""

from __future__ import annotations

import logging

from ..context.context_builder import ContextBuilder
from ..context.context_retriever import RetrievalConfig
from ..generation.context_analyzer import ContextAnalyzer
from ..generation.local_cache import SchemaVersionLocalCache
from ..generation.models import AnalyzedContext, QuestionAnalysis
from ..generation.question_analyzer import QuestionAnalyzer
from ..providers.base import LLMProvider, TokenUsage
from .models import AnalyticsTaskSpec, SQLTaskArtifact

logger = logging.getLogger(__name__)


class DatabaseContextAgent:
    """Retrieves schema-verified compact database context for planned tasks."""

    def __init__(
        self,
        *,
        context_builder: ContextBuilder,
        context_provider: LLMProvider,
        local_cache: SchemaVersionLocalCache | None = None,
        retrieval_config: RetrievalConfig | None = None,
    ) -> None:
        self._question_analyzer = QuestionAnalyzer()
        self._analyzer = ContextAnalyzer(
            context_builder,
            context_provider,
            retrieval_config=retrieval_config,
            local_cache=local_cache or SchemaVersionLocalCache(),
        )
        self._builder = context_builder

    def prepare_task_context(
        self,
        task_spec: AnalyticsTaskSpec,
    ) -> tuple[SQLTaskArtifact, QuestionAnalysis, AnalyzedContext, TokenUsage | None]:
        """Run deterministic local context retrieval first, falling back to Gemini only when ambiguous/empty."""
        q_analysis = self._question_analyzer.analyze(task_spec.sub_question)
        local_ctx = self._analyzer.analyze_local(q_analysis)

        needs_llm_fallback = any(
            a.code.startswith("AMBIGUOUS_JOIN_PATH::")
            for a in local_ctx.blocking_ambiguities
        ) or (not local_ctx.relevant_tables and bool(q_analysis.candidate_domains))

        analyzed_ctx = (
            self._analyzer.analyze(q_analysis)
            if needs_llm_fallback
            else local_ctx
        )

        if analyzed_ctx.blocking_ambiguities or not analyzed_ctx.relevant_tables:
            status = "clarification_required"
        else:
            status = "context_ready"

        artifact = SQLTaskArtifact(
            task_id=task_spec.task_id,
            sub_question=task_spec.sub_question,
            purpose=task_spec.purpose,
            status=status,  # type: ignore[arg-type]
            relevant_tables=list(analyzed_ctx.relevant_tables),
            analyzed_context=analyzed_ctx.model_dump(mode="json"),
            assumptions=list(analyzed_ctx.non_blocking_assumptions),
            warnings=list(analyzed_ctx.warnings),
        )
        return artifact, q_analysis, analyzed_ctx, analyzed_ctx.llm_usage
