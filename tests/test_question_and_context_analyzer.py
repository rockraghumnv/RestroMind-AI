"""Tests for QuestionAnalyzer and ContextAnalyzer schema grounding."""

from __future__ import annotations

import json

import pytest

from backend.app.analytics_engine.context import ContextBuilder
from backend.app.analytics_engine.generation import (
    ContextAnalyzer,
    InvalidModelOutputError,
    QuestionAnalysisError,
    QuestionAnalyzer,
    SchemaGroundingError,
)
from backend.app.analytics_engine.providers import LLMResponse, MockLLMProvider


def test_question_analyzer_extracts_dates_metrics_dimensions_and_missing_info() -> None:
    qa = QuestionAnalyzer()

    with pytest.raises(QuestionAnalysisError):
        qa.analyze("   ")

    sales_q = qa.analyze("What are net sales by outlet and channel in October 2026?")
    assert "net_sales" in sales_q.requested_metrics
    assert "outlet" in sales_q.dimensions
    assert "channel" in sales_q.dimensions
    assert sales_q.date_range is not None
    assert sales_q.date_range.start_date == "2026-10-01"
    assert sales_q.date_range.end_date_exclusive == "2026-11-01"
    assert sales_q.output_granularity == "outlet_channel"

    purch_q = qa.analyze("Compare purchases across outlets for October and November 2026.")
    assert purch_q.date_range is not None
    assert purch_q.date_range.start_date == "2026-10-01"
    assert purch_q.date_range.end_date_exclusive == "2026-12-01"
    assert "purchase_total" in purch_q.requested_metrics
    assert "outlet" in purch_q.dimensions

    vendor_q = qa.analyze("How much do we owe vendors right now, and what is overdue?")
    assert "vendor_outstanding" in vendor_q.requested_metrics
    assert "vendor_overdue" in vendor_q.requested_metrics
    assert vendor_q.date_range is not None
    assert vendor_q.date_range.grain == "latest_snapshot"
    assert any("right now" in m for m in vendor_q.missing_information)


def test_context_analyzer_preserves_required_date_column_and_prunes_incidental_cash_accounts() -> None:
    cb = ContextBuilder(include_live_db=False)
    qa = QuestionAnalyzer()
    provider = MockLLMProvider()
    analyzer = ContextAnalyzer(cb, provider)

    q2_analysis = qa.analyze("Compare purchases across outlets for October and November 2026.")
    q2_ctx = analyzer.analyze(q2_analysis)
    cols_by_tbl = q2_ctx.allowed_columns_by_table()
    assert "purchase_invoices" in q2_ctx.relevant_tables
    assert "outlets" in q2_ctx.relevant_tables
    assert "invoice_date" in cols_by_tbl["purchase_invoices"]
    assert q2_ctx.blocking_ambiguities == []

    q8_analysis = qa.analyze("Compare outlet-wise sales, purchases, and petty cash expenses for October 2026.")
    q8_ctx = analyzer.analyze(q8_analysis)
    assert set(q8_ctx.relevant_tables) == {
        "outlets",
        "daily_sales",
        "purchase_invoices",
        "petty_cash_expenses",
    }
    assert "cash_handling_accounts" not in q8_ctx.relevant_tables
    assert q8_ctx.aggregation_grain == "independent_cte_per_fact"
    assert q8_ctx.blocking_ambiguities == []


def test_context_analyzer_blocks_restricted_or_hallucinated_schema_objects() -> None:
    cb = ContextBuilder(include_live_db=False)
    qa = QuestionAnalyzer().analyze("What are net sales by outlet in October 2026?")

    restricted_provider = MockLLMProvider(
        scripted_responses=[
            LLMResponse(
                content=json.dumps(
                    {
                        "selected_tables": ["tenants", "daily_sales"],
                        "selected_columns": {"tenants": ["id"], "daily_sales": ["net_sales"]},
                        "selected_relationships": [],
                        "aggregation_grain": "grouped",
                        "blocking_ambiguities": [],
                        "non_blocking_assumptions": [],
                        "reasoning": "attempted restricted table access",
                    }
                ),
                model_name="mock-v1",
                provider_name="mock",
            )
        ]
    )
    with pytest.raises(SchemaGroundingError, match="restricted table 'tenants'"):
        ContextAnalyzer(cb, restricted_provider).analyze(qa)

    bad_col_provider = MockLLMProvider(
        scripted_responses=[
            LLMResponse(
                content=json.dumps(
                    {
                        "selected_tables": ["daily_sales"],
                        "selected_columns": {"daily_sales": ["nonexistent_column"]},
                        "selected_relationships": [],
                        "aggregation_grain": "grouped",
                        "blocking_ambiguities": [],
                        "non_blocking_assumptions": [],
                        "reasoning": "hallucinated column",
                    }
                ),
                model_name="mock-v1",
                provider_name="mock",
            )
        ]
    )
    with pytest.raises(SchemaGroundingError, match="unknown column 'daily_sales.nonexistent_column'"):
        ContextAnalyzer(cb, bad_col_provider).analyze(qa)

    malformed_provider = MockLLMProvider(
        scripted_responses=[
            LLMResponse(content="not-json", model_name="mock-v1", provider_name="mock")
        ]
    )
    with pytest.raises(InvalidModelOutputError):
        ContextAnalyzer(cb, malformed_provider).analyze(qa)


def test_context_analyzer_preserves_structural_tenant_pk_and_fk_keys() -> None:
    cb = ContextBuilder(include_live_db=False)
    qa = QuestionAnalyzer().analyze("Which Swiggy and Zomato payouts in October 2026 are pending?")
    display_only_provider = MockLLMProvider(
        scripted_responses=[
            LLMResponse(
                content=json.dumps(
                    {
                        "selected_tables": ["aggregator_payouts", "outlets"],
                        "selected_columns": {
                            "aggregator_payouts": ["aggregator", "payout_expected", "amount_received", "status"],
                            "outlets": ["outlet_code", "outlet_name"],
                        },
                        "selected_relationships": ["fk_aggregator_payouts_tenant_outlet"],
                        "aggregation_grain": "filtered_rows",
                        "blocking_ambiguities": [],
                        "non_blocking_assumptions": [],
                        "reasoning": "selected display columns",
                    }
                ),
                model_name="mock-v1",
                provider_name="mock",
            )
        ]
    )
    ctx = ContextAnalyzer(cb, display_only_provider).analyze(qa)
    cols = ctx.allowed_columns_by_table()
    assert {"tenant_id", "id", "outlet_id"}.issubset(cols["aggregator_payouts"])
    assert {"tenant_id", "id"}.issubset(cols["outlets"])
