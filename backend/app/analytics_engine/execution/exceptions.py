"""Exceptions for SQLGlot AST validation and read-only PostgreSQL execution."""

from __future__ import annotations


class SQLExecutionLayerError(Exception):
    """Base exception for Stage 3-preview validation and read-only execution."""


class SQLValidationError(SQLExecutionLayerError):
    """Raised when generated SQL fails PostgreSQL AST, schema, or security validation."""


class ReadOnlyConfigurationError(SQLExecutionLayerError):
    """Raised when read-only DB credentials are missing, insecure, or misconfigured."""


class ReadOnlyExecutionError(SQLExecutionLayerError):
    """Raised when executing validated read-only SQL against PostgreSQL fails."""
