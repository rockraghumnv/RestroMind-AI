"""Public request and response models for invoking the LangGraph analytics workflow."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class AnalyticsChatRequest(BaseModel):
    """Trusted server-authenticated analytics request passed into LangGraph."""

    request_id: str
    message: str = Field(min_length=1)
    trusted_tenant_id: str = Field(min_length=1)
    tenant_label: str = "RestroMind Tenant"
    telegram_user_id: int
    telegram_chat_id: int
    thread_id: str = Field(min_length=1)


class AnalyticsChatResponse(BaseModel):
    """Final orchestrated output returned to Telegram or future API callers."""

    request_id: str
    thread_id: str
    status: str  # "success" | "clarification_required" | "out_of_scope" | "quota_exhausted" | "error"
    response_text: str
    suggested_follow_ups: list[str] = Field(default_factory=list)
    pdf_path: str | None = None
    pdf_filename: str | None = None
    report_title: str | None = None
    warnings: list[str] = Field(default_factory=list)
    execution_metrics: dict[str, Any] = Field(default_factory=dict)
