"""Pydantic v2 structured contracts shared across multi-agent LangGraph nodes."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


class ConversationTurn(BaseModel):
    """Compact conversation turn retained in thread checkpoint memory."""

    role: Literal["user", "assistant"]
    content: str
    intent_type: str | None = None
    resolved_question: str | None = None


class IntentDecision(BaseModel):
    """Structured output of Agent 1 (Conversation & Intent Agent)."""

    intent_type: Literal[
        "new_analytics",
        "follow_up",
        "clarification_response",
        "report_request",
        "out_of_scope",
        "greeting",
    ]
    resolved_question: str = Field(
        min_length=1,
        description="Self-contained analytics question with follow-up pronouns/periods/filters resolved from history.",
    )
    is_supported_analytics: bool = True
    wants_pdf_report: bool = False
    reuse_previous_results_for_report: bool = Field(
        default=False,
        description="True only when user asks to export/PDF/summarize data already fetched in the immediately prior turn.",
    )
    requested_metrics: list[str] = Field(default_factory=list)
    dimensions: list[str] = Field(default_factory=list)
    time_scope: str = ""
    filters: list[str] = Field(default_factory=list)
    comparisons: list[str] = Field(default_factory=list)
    needs_clarification: bool = False
    clarification_question: str | None = None
    reasoning: str = ""


class AnalyticsTaskSpec(BaseModel):
    """Single analytical sub-query unit inside an AnalyticalPlan."""

    task_id: str = Field(min_length=1, description="Short identifier such as t1, t2, t3.")
    sub_question: str = Field(
        min_length=1,
        description="Clear, focused analytics question targeting one coherent database grain or comparison slice.",
    )
    purpose: str = Field(min_length=1)
    depends_on: list[str] = Field(default_factory=list)
    priority: int = Field(default=1, ge=1, le=20)


class AnalyticalPlan(BaseModel):
    """Structured output of Agent 2 (Analytics Planning Agent)."""

    plan_summary: str = Field(min_length=1)
    requires_multi_query: bool = False
    tasks: list[AnalyticsTaskSpec] = Field(default_factory=list)
    comparison_strategy: str = "direct"
    blocking_ambiguities: list[str] = Field(default_factory=list)
    clarification_question: str | None = None
    recommended_pdf_report: bool = False


class SQLTaskArtifact(BaseModel):
    """Execution lifecycle artifact for one analytical SQL task."""

    task_id: str
    sub_question: str
    purpose: str
    status: Literal[
        "pending",
        "context_ready",
        "clarification_required",
        "sql_generated",
        "validated",
        "validation_failed",
        "executed",
        "execution_failed",
    ] = "pending"
    relevant_tables: list[str] = Field(default_factory=list)
    analyzed_context: dict[str, Any] = Field(default_factory=dict)
    sql_query: str | None = None
    parameters: dict[str, Any] = Field(
        default_factory=dict,
        description="Non-tenant bound parameters only; never include 'tenant_id'.",
    )
    explanation: str = ""
    assumptions: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    validation_report: dict[str, Any] | None = None
    execution_result: dict[str, Any] | None = None
    error_message: str | None = None
    repair_attempts: int = 0
    repair_notes: list[str] = Field(default_factory=list)


class SQLRepairDraft(BaseModel):
    """Structured output produced by the SQL Repair Agent."""

    sql_query: str = Field(min_length=1)
    parameters: dict[str, Any] = Field(
        default_factory=dict,
        description="Only non-tenant :param_name bind values; MUST NOT contain 'tenant_id'.",
    )
    fix_summary: str = Field(min_length=1)


class ResultGapDecision(BaseModel):
    """Structured output returned by Result Evaluation when assessing analytical completeness."""

    is_sufficient: bool = True
    summary: str = ""
    followup_sub_questions: list[str] = Field(default_factory=list)
    quality_flags: list[str] = Field(default_factory=list)


class EvidenceItem(BaseModel):
    """Python-verified numeric or categorical fact cited by LLM analysts and answer writers."""

    evidence_id: str
    source_task_id: str
    metric: str
    value: str
    numeric_value: float | None = None
    unit: str = "INR"
    dimensions: dict[str, str] = Field(default_factory=dict)
    date_range: str = ""
    filters: list[str] = Field(default_factory=list)
    source_tables: list[str] = Field(default_factory=list)


class EvidenceLedger(BaseModel):
    """Collection of verified facts extracted purely from validated PostgreSQL results."""

    items: list[EvidenceItem] = Field(default_factory=list)
    dataset_summaries: list[dict[str, Any]] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    row_count_total: int = 0

    def valid_ids(self) -> set[str]:
        return {item.evidence_id for item in self.items}


class InsightFinding(BaseModel):
    """Single business insight linked to one or more verified EvidenceItem IDs."""

    headline: str = Field(min_length=1)
    detail: str = Field(min_length=1)
    evidence_ids: list[str] = Field(default_factory=list)
    category: Literal["ranking", "trend", "comparison", "anomaly", "risk", "limitation"] = "comparison"


class InsightReport(BaseModel):
    """Structured output of Agent 8 (Analytics & Insight Agent)."""

    executive_overview: str = Field(min_length=1)
    findings: list[InsightFinding] = Field(default_factory=list)
    data_limitations: list[str] = Field(default_factory=list)
    recommended_actions: list[str] = Field(default_factory=list)


class AnswerDraft(BaseModel):
    """Structured output of Agent 9 (Answer Generation Agent)."""

    response_markdown: str = Field(min_length=1)
    referenced_evidence_ids: list[str] = Field(default_factory=list)
    suggested_follow_ups: list[str] = Field(default_factory=list)
    caveats_included: list[str] = Field(default_factory=list)


class ReportDecision(BaseModel):
    """Decision metadata on whether to build & deliver a PDF report."""

    should_generate_pdf: bool = False
    explicit_request: bool = False
    reasons: list[str] = Field(default_factory=list)
    report_title: str = "RestroMind AI Analytics Report"
    reporting_period: str = ""


class ChartRecommendation(BaseModel):
    """Structured chart specification grounded strictly in executed task datasets."""

    source_task_id: str
    title: str
    chart_type: Literal["bar", "grouped_bar", "line"] = "bar"
    label_column: str
    value_columns: list[str] = Field(min_length=1)
    max_items: int = Field(default=10, ge=2, le=20)
    y_axis_label: str = "Amount (INR)"


class ReportSectionDraft(BaseModel):
    """Section authored by the Report Content Agent for PDF assembly."""

    heading: str
    body: str
    evidence_ids: list[str] = Field(default_factory=list)


class ReportContentDraft(BaseModel):
    """Structured narrative & visual plan authored by the Report Content Agent."""

    report_title: str = Field(min_length=1)
    subtitle: str = ""
    reporting_period: str = ""
    executive_summary: str = Field(min_length=1)
    sections: list[ReportSectionDraft] = Field(default_factory=list)
    chart_recommendations: list[ChartRecommendation] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)
    recommendations: list[str] = Field(default_factory=list)
    methodology_notes: list[str] = Field(default_factory=list)
    referenced_evidence_ids: list[str] = Field(default_factory=list)
