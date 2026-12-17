"""Typed exceptions for the RestroMind AI LangGraph orchestration layer."""

from __future__ import annotations


class GraphOrchestrationError(Exception):
    """Base error raised by LangGraph workflow orchestration."""


class GraphAuthenticationError(GraphOrchestrationError):
    """Raised when trusted tenant/user context is missing or invalid."""


class CheckpointError(GraphOrchestrationError):
    """Raised when conversation checkpoint initialization or reset fails."""
