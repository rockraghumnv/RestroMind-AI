"""End-to-end Stage 2 Dynamic SQL Generation pipeline orchestrator."""

from __future__ import annotations

from typing import Literal

from ..context.context_builder import ContextBuilder
from ..context.context_retriever import RetrievalConfig
from ..providers.base import LLMProvider
from .context_analyzer import ContextAnalyzer
from .local_cache import SchemaVersionLocalCache
from .models import SQLGenerationResult
from .question_analyzer import QuestionAnalyzer
from .sql_generator import SQLGenerator

AnalysisMode = Literal["two_call", "one_call", "auto"]


class DynamicSQLPipeline:
    """Coordinates QuestionAnalyzer -> ContextBuilder -> ContextAnalyzer -> SQLGenerator."""

    def __init__(
        self,
        *,
        context_provider: LLMProvider,
        sql_provider: LLMProvider | None = None,
        context_builder: ContextBuilder | None = None,
        question_analyzer: QuestionAnalyzer | None = None,
        retrieval_config: RetrievalConfig | None = None,
        include_live_db: bool = False,
        analysis_mode: AnalysisMode = "auto",
        local_cache: SchemaVersionLocalCache | None = None,
    ) -> None:
        self._builder = context_builder or ContextBuilder(include_live_db=include_live_db)
        self._question_analyzer = question_analyzer or QuestionAnalyzer()
        self._local_cache = local_cache or SchemaVersionLocalCache()
        self._context_analyzer = ContextAnalyzer(
            self._builder,
            context_provider,
            retrieval_config=retrieval_config,
            local_cache=self._local_cache,
        )
        self._sql_generator = SQLGenerator(sql_provider or context_provider)
        self._analysis_mode: AnalysisMode = analysis_mode

    @property
    def context_builder(self) -> ContextBuilder:
        return self._builder

    @property
    def local_cache(self) -> SchemaVersionLocalCache:
        return self._local_cache

    @property
    def analysis_mode(self) -> AnalysisMode:
        return self._analysis_mode

    def generate(
        self,
        question: str,
        *,
        mode: AnalysisMode | None = None,
    ) -> SQLGenerationResult:
        """Analyze question, prepare verified context (1-call or 2-call), and generate SQL."""
        active_mode = mode or self._analysis_mode
        q_analysis = self._question_analyzer.analyze(question)

        if active_mode == "one_call":
            analyzed_context = self._context_analyzer.analyze_local(q_analysis)
        elif active_mode == "auto":
            local_ctx = self._context_analyzer.analyze_local(q_analysis)
            # Fall back to LLM context call only if deterministic context is ambiguous
            # due to multi-path joins or failed to match candidate tables cleanly.
            needs_llm_fallback = any(
                a.code.startswith("AMBIGUOUS_JOIN_PATH::")
                for a in local_ctx.blocking_ambiguities
            ) or (not local_ctx.relevant_tables and bool(q_analysis.candidate_domains))
            analyzed_context = (
                self._context_analyzer.analyze(q_analysis)
                if needs_llm_fallback
                else local_ctx
            )
        else:
            analyzed_context = self._context_analyzer.analyze(q_analysis)

        return self._sql_generator.generate(q_analysis, analyzed_context)
