"""Stage 2 Dynamic SQL Generation package."""

from .context_analyzer import ContextAnalyzer
from .exceptions import (
    ContextAnalysisError,
    InvalidModelOutputError,
    ProviderExecutionError,
    QuestionAnalysisError,
    SchemaGroundingError,
    SQLGenerationError,
)
from .local_cache import SchemaVersionLocalCache
from .models import (
    AmbiguityItem,
    AnalyzedContext,
    ColumnSummary,
    ContextSelectionDecision,
    DateRangeSpec,
    GenerationStatus,
    QuestionAnalysis,
    SQLGenerationDraft,
    SQLGenerationResult,
)
from .pipeline import AnalysisMode, DynamicSQLPipeline
from .prompts import build_context_analysis_messages, build_sql_generation_messages
from .question_analyzer import QuestionAnalyzer
from .sql_generator import SQLGenerator

__all__ = [
    "AmbiguityItem",
    "AnalysisMode",
    "AnalyzedContext",
    "ColumnSummary",
    "ContextAnalyzer",
    "ContextAnalysisError",
    "ContextSelectionDecision",
    "DateRangeSpec",
    "DynamicSQLPipeline",
    "GenerationStatus",
    "InvalidModelOutputError",
    "ProviderExecutionError",
    "QuestionAnalysis",
    "QuestionAnalysisError",
    "QuestionAnalyzer",
    "SQLGenerationDraft",
    "SQLGenerationError",
    "SQLGenerationResult",
    "SQLGenerator",
    "SchemaGroundingError",
    "SchemaVersionLocalCache",
    "build_context_analysis_messages",
    "build_sql_generation_messages",
]
