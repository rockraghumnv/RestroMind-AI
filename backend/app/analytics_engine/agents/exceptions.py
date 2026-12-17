"""Typed exceptions for specialist analytics agents."""

from __future__ import annotations


class AgentLayerError(Exception):
    """Base error raised by RestroMind AI specialist agents."""


class IntentAnalysisError(AgentLayerError):
    """Raised when the Conversation & Intent Agent fails."""


class PlanningError(AgentLayerError):
    """Raised when the Analytics Planning Agent fails."""


class SQLRepairError(AgentLayerError):
    """Raised when the SQL Repair Agent fails to produce a valid repair."""


class ResultEvaluationError(AgentLayerError):
    """Raised when Result Evaluation encounters an unrecoverable failure."""


class InsightGenerationError(AgentLayerError):
    """Raised when the Analytics & Insight Agent fails."""


class AnswerGenerationError(AgentLayerError):
    """Raised when the LLM Answer Generation Agent fails."""


class EvidenceValidationError(AgentLayerError):
    """Raised when LLM output cites nonexistent evidence or violates financial grounding."""


class ReportContentError(AgentLayerError):
    """Raised when the Report Content Agent fails to compose structured report data."""
