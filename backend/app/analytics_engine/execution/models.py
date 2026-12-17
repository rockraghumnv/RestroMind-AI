"""Pydantic models for SQL AST validation and read-only PostgreSQL execution."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class ExecutionConfig(BaseModel):
    """Immutable server-controlled execution limits (cannot be overridden by LLMs)."""

    model_config = ConfigDict(frozen=True)

    timeout_ms: int = Field(default=10_000, ge=100, le=10_000)
    max_rows: int = Field(default=500, ge=1, le=500)


class SQLValidationReport(BaseModel):
    """Structured outcome produced by SQLGlot AST validation."""

    valid: bool
    normalized_sql: str
    statement_type: Literal["SELECT"] = "SELECT"
    cte_names: list[str] = Field(default_factory=list)
    referenced_tables: list[str] = Field(default_factory=list)
    referenced_columns: dict[str, list[str]] = Field(default_factory=dict)
    parameter_names: list[str] = Field(default_factory=list)
    limit_applied: int = 500
    limit_injected: bool = False
    tenant_scoping_verified: bool = False
    warnings: list[str] = Field(default_factory=list)


class SQLExecutionResult(BaseModel):
    """Structured result returned by ReadOnlyPostgreSQLExecutor."""

    status: Literal["success", "failed"]
    columns: list[str] = Field(default_factory=list)
    rows: list[dict[str, Any]] = Field(default_factory=list)
    row_count: int = 0
    truncated_to_limit: bool = False
    execution_duration_ms: float = 0.0
    database_role: str | None = None
    read_only_verified: bool = False
    error: str | None = None
