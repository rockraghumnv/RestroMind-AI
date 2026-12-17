"""Exceptions for Stage 2 dynamic SQL generation pipeline."""

from __future__ import annotations


class SQLGenerationError(Exception):
    """Base exception for Stage 2 dynamic SQL generation errors."""


class QuestionAnalysisError(SQLGenerationError):
    """Raised when the natural-language question cannot be analyzed (e.g. empty input)."""


class ContextAnalysisError(SQLGenerationError):
    """Raised when Stage 1 retrieval or Stage 2 context analysis fails."""


class SchemaGroundingError(SQLGenerationError):
    """Raised when model output references unpermitted or nonexistent schema objects."""


class InvalidModelOutputError(SQLGenerationError):
    """Raised when LLM-generated SQL or parameters violate structural or binding rules."""


class ProviderExecutionError(SQLGenerationError):
    """Raised when the underlying LLM provider fails during context or SQL generation."""
