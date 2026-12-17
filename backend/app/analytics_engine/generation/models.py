"""Pydantic models for Stage 2 question analysis, context selection, and SQL output."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator

from ..providers.base import TokenUsage

GenerationStatus = Literal["success", "clarification_required"]


class DateRangeSpec(BaseModel):
    """Normalized temporal window extracted from a user's question."""

    start_date: str | None = None
    end_date_exclusive: str | None = None
    raw_expression: str | None = None
    grain: str | None = None


class QuestionAnalysis(BaseModel):
    """Structured business understanding extracted from a natural-language question."""

    original_question: str = Field(min_length=1)
    business_intent: str
    summary: str
    requested_metrics: list[str] = Field(default_factory=list)
    dimensions: list[str] = Field(default_factory=list)
    date_range: DateRangeSpec | None = None
    filters: list[str] = Field(default_factory=list)
    sorting: list[str] = Field(default_factory=list)
    limit: int | None = None
    output_granularity: str = "unspecified"
    potential_ambiguities: list[str] = Field(default_factory=list)
    missing_information: list[str] = Field(default_factory=list)
    candidate_domains: list[str] = Field(default_factory=list)


class AmbiguityItem(BaseModel):
    """Clarification item surfaced during context analysis or ambiguity checking."""

    code: str
    message: str
    involved_tables: list[str] = Field(default_factory=list)
    clarification_options: list[str] = Field(default_factory=list)
    blocking: bool = True


class ColumnSummary(BaseModel):
    """Compact schema-grounded column descriptor passed to SQL generation."""

    table_name: str
    column_name: str
    data_type: str
    pg_type: str | None = None
    nullable: bool = False
    semantic_role: str = ""
    business_meaning: str = ""


class ContextSelectionDecision(BaseModel):
    """Structured output returned by Call 1 (Context Analysis)."""

    selected_tables: list[str] = Field(default_factory=list)
    selected_columns: dict[str, list[str]] = Field(default_factory=dict)
    selected_relationships: list[str] = Field(default_factory=list)
    aggregation_grain: str = "unspecified"
    blocking_ambiguities: list[AmbiguityItem] = Field(default_factory=list)
    non_blocking_assumptions: list[str] = Field(default_factory=list)
    reasoning: str = ""


class AnalyzedContext(BaseModel):
    """Schema-verified compact knowledge bundle supplied to SQLGenerator."""

    schema_version: str = Field(min_length=1)
    question: str = Field(min_length=1)
    question_analysis: QuestionAnalysis
    relevant_tables: list[str] = Field(default_factory=list)
    table_details: list[dict[str, Any]] = Field(default_factory=list)
    relevant_columns: list[ColumnSummary] = Field(default_factory=list)
    relationships: list[dict[str, Any]] = Field(default_factory=list)
    valid_join_paths: list[dict[str, Any]] = Field(default_factory=list)
    business_definitions: list[dict[str, Any]] = Field(default_factory=list)
    aggregation_grain: str = "unspecified"
    warnings: list[str] = Field(default_factory=list)
    ambiguities: list[AmbiguityItem] = Field(default_factory=list)
    blocking_ambiguities: list[AmbiguityItem] = Field(default_factory=list)
    non_blocking_assumptions: list[str] = Field(default_factory=list)
    analysis_reasoning: str = ""
    llm_usage: TokenUsage | None = None

    def allowed_columns_by_table(self) -> dict[str, set[str]]:
        """Map each selected table to its permitted column names."""
        allowed: dict[str, set[str]] = {t: set() for t in self.relevant_tables}
        for col in self.relevant_columns:
            allowed.setdefault(col.table_name, set()).add(col.column_name)
        return allowed


class SQLGenerationDraft(BaseModel):
    """Structured output returned by Call 2 (Dynamic SQL Generation)."""

    interpreted_intent: str = Field(min_length=1)
    sql_query: str = Field(min_length=1)
    parameters: dict[str, Any] = Field(
        default_factory=dict,
        description=(
            "Values ONLY for non-tenant :param_name SQL placeholders (dates, strings, "
            "numbers, limits). MUST NOT contain a 'tenant_id' key; :tenant_id is bound server-side."
        ),
    )
    used_tables: list[str] = Field(default_factory=list)
    used_columns: dict[str, list[str]] = Field(default_factory=dict)
    explanation: str = Field(min_length=1)
    assumptions: list[str] = Field(default_factory=list)


class SQLGenerationResult(BaseModel):
    """Final structured Stage 2 output ready for future Stage 3 validation/execution."""

    status: GenerationStatus
    original_question: str = Field(min_length=1)
    interpreted_intent: str
    relevant_tables: list[str] = Field(default_factory=list)
    relevant_columns: list[ColumnSummary] = Field(default_factory=list)
    sql_query: str | None = None
    parameters: dict[str, Any] = Field(
        default_factory=dict,
        description=(
            "Values ONLY for non-tenant :param_name SQL placeholders (dates, strings, "
            "numbers, limits). MUST NOT contain a 'tenant_id' key; :tenant_id is bound server-side."
        ),
    )
    explanation: str
    assumptions: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    ambiguities: list[AmbiguityItem] = Field(default_factory=list)
    schema_version: str = Field(min_length=1)
    metadata: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _enforce_status_invariants(self) -> "SQLGenerationResult":
        if self.status == "clarification_required":
            if self.sql_query is not None:
                raise ValueError(
                    "sql_query must be None when status is 'clarification_required'."
                )
            if self.parameters:
                raise ValueError(
                    "parameters must be empty when status is 'clarification_required'."
                )
        elif not self.sql_query or not self.sql_query.strip():
            raise ValueError("sql_query must be non-empty when status is 'success'.")
        return self
