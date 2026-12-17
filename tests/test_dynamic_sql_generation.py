"""End-to-end Stage 2 Dynamic SQL Generation tests using offline MockLLMProvider."""

from __future__ import annotations

import json

import pytest

from backend.app.analytics_engine.context import ContextBuilder
from backend.app.analytics_engine.generation import (
    DynamicSQLPipeline,
    InvalidModelOutputError,
    ProviderExecutionError,
    SchemaGroundingError,
)
from backend.app.analytics_engine.providers import (
    LLMResponse,
    MockLLMProvider,
    ProviderTimeoutError,
)


def _make_pipeline(provider: MockLLMProvider | None = None) -> tuple[DynamicSQLPipeline, MockLLMProvider]:
    mock_provider = provider or MockLLMProvider()
    pipeline = DynamicSQLPipeline(
        context_provider=mock_provider,
        sql_provider=mock_provider,
        context_builder=ContextBuilder(include_live_db=False),
        analysis_mode="two_call",
    )
    return pipeline, mock_provider


def test_q1_net_sales_by_outlet_and_channel_oct_2026() -> None:
    pipeline, provider = _make_pipeline()
    res = pipeline.generate("What are net sales by outlet and channel in October 2026?")

    assert res.status == "success"
    assert set(res.relevant_tables) == {"daily_sales", "outlets"}
    assert "bank_statement_transactions" not in res.relevant_tables
    assert res.parameters == {"start_date": "2026-10-01", "end_date": "2026-11-01"}
    assert "tenant_id" not in res.parameters
    assert ":tenant_id" in res.sql_query
    assert ":start_date" in res.sql_query
    assert ":end_date" in res.sql_query
    assert "'2026-10-01'" not in res.sql_query
    assert "SUM(ds.net_sales)" in res.sql_query
    assert "GROUP BY o.outlet_code, o.outlet_name, ds.channel" in res.sql_query
    assert len(provider.call_history) == 2
    assert provider.call_history[0].task_type == "context_analysis"
    assert provider.call_history[1].task_type == "sql_generation"
    # Confirm Call 2 received compact context only (not unrelated tables like vendor_payable_snapshots)
    assert "vendor_payable_snapshots" not in provider.call_history[1].messages[1].content


def test_q2_compare_purchases_across_outlets_oct_and_nov_2026() -> None:
    pipeline, _ = _make_pipeline()
    res = pipeline.generate("Compare purchases across outlets for October and November 2026.")

    assert res.status == "success"
    assert set(res.relevant_tables) == {"purchase_invoices", "outlets"}
    assert res.parameters == {"start_date": "2026-10-01", "end_date": "2026-12-01"}
    assert "pi.invoice_date >= :start_date" in res.sql_query
    assert "pi.invoice_date < :end_date" in res.sql_query
    assert "pi.tenant_id = o.tenant_id" in res.sql_query or "o.tenant_id = pi.tenant_id" in res.sql_query
    assert any("CK" in a for a in res.assumptions)
    assert any("bill_to_label" in w for w in res.warnings)


def test_q3_swiggy_and_zomato_payouts_short_or_pending_preserves_nulls() -> None:
    pipeline, _ = _make_pipeline()
    res = pipeline.generate("Which Swiggy and Zomato payouts have short receipts or are pending?")

    assert res.status == "success"
    assert set(res.relevant_tables) == {"aggregator_payouts", "outlets"}
    assert "ap.amount_received IS NULL" in res.sql_query
    assert "COALESCE(ap.amount_received" not in res.sql_query
    assert "COALESCE(ap.difference" not in res.sql_query
    assert res.parameters.get("aggregators") == ["swiggy", "zomato"]
    assert res.parameters.get("zero_diff") == 0


def test_q4_vendor_payables_and_overdue_uses_single_latest_snapshot_grain() -> None:
    pipeline, _ = _make_pipeline()
    res = pipeline.generate("How much do we owe vendors right now, and what is overdue?")

    assert res.status == "success"
    assert set(res.relevant_tables) == {"vendors", "vendor_payable_snapshots"}
    assert "MAX(as_of_date)" in res.sql_query
    assert "SUM(vps.outstanding_amount)" not in res.sql_query
    assert "overdue_1_30_days" in res.sql_query
    assert "overdue_90_plus_days" in res.sql_query
    assert ":tenant_id" in res.sql_query


def test_q5_unpaid_catering_invoices_succeeds_without_double_counting_pos() -> None:
    pipeline, _ = _make_pipeline()
    res = pipeline.generate("Show unpaid catering invoices.")

    assert res.status == "success"
    assert res.relevant_tables == ["catering_invoices"]
    assert "ci.balance > :min_open_balance" in res.sql_query
    assert res.parameters == {"min_open_balance": 0}
    assert "daily_sales" not in res.sql_query


def test_q6_catering_revenue_and_balances_triggers_clarification_without_sql_call() -> None:
    pipeline, provider = _make_pipeline()
    res = pipeline.generate("Show catering revenue and unpaid catering balances.")

    assert res.status == "clarification_required"
    assert res.sql_query is None
    assert res.parameters == {}
    assert any(a.code == "AMBIGUOUS_CATERING_SOURCE" and a.blocking for a in res.ambiguities)
    # Must stop after Call 1 context analysis without calling SQL generation.
    assert len(provider.call_history) == 1
    assert provider.call_history[0].task_type == "context_analysis"


def test_q7_bank_closing_balance_inflows_and_outflows_respects_ledger_rules() -> None:
    pipeline, _ = _make_pipeline()
    res = pipeline.generate("What is our bank closing balance, inflows, and outflows?")

    assert res.status == "success"
    assert set(res.relevant_tables) == {"bank_statement_transactions", "bank_accounts"}
    assert "SUM(bst.balance)" not in res.sql_query
    assert "is_opening_balance IS FALSE" in res.sql_query
    assert "ROW_NUMBER() OVER" in res.sql_query
    assert "withdrawal_dr IS NOT NULL" in res.sql_query
    assert ":tenant_id" in res.sql_query


def test_q8_multi_fact_outlet_comparison_uses_independent_ctes_to_prevent_fanout() -> None:
    pipeline, _ = _make_pipeline()
    res = pipeline.generate(
        "Compare outlet-wise sales, purchases, and petty cash expenses for October 2026."
    )

    assert res.status == "success"
    assert set(res.relevant_tables) == {
        "outlets",
        "daily_sales",
        "purchase_invoices",
        "petty_cash_expenses",
    }
    assert res.parameters == {"start_date": "2026-10-01", "end_date": "2026-11-01"}
    # Each fact table must be pre-aggregated in its own CTE before joining outlets
    assert "sales_agg AS (" in res.sql_query
    assert "purchases_agg AS (" in res.sql_query
    assert "petty_cash_agg AS (" in res.sql_query
    assert "GROUP BY ds.tenant_id, ds.outlet_id" in res.sql_query
    assert "GROUP BY pi.tenant_id, pi.outlet_id" in res.sql_query
    assert "GROUP BY pce.tenant_id, pce.outlet_id" in res.sql_query


def test_additional_dynamic_variation_and_ambiguous_vendor_question() -> None:
    pipeline, _ = _make_pipeline()

    # Different natural-language query generates distinct SQL dynamically
    petty_res = pipeline.generate("Show petty cash expenses by outlet in September 2026.")
    assert petty_res.status == "success"
    assert set(petty_res.relevant_tables) == {"outlets", "petty_cash_expenses"}
    assert petty_res.parameters == {"start_date": "2026-09-01", "end_date": "2026-10-01"}
    assert "pce.expense_date >= :start_date" in petty_res.sql_query
    assert "SUM(pce.amount)" in petty_res.sql_query

    # Unresolved vendor grain (no overdue/aging nor invoice cue) asks clarification
    amb_vendor = pipeline.generate("How much do we owe vendors?")
    assert amb_vendor.status == "clarification_required"
    assert amb_vendor.sql_query is None
    assert any(a.code == "AMBIGUOUS_VENDOR_PAYABLE_GRAIN" for a in amb_vendor.ambiguities)

    # Unmatched generic prompt asks clarification
    unknown = pipeline.generate("Show executive highlights")
    assert unknown.status == "clarification_required"
    assert unknown.sql_query is None


def test_sql_generator_rejects_unpermitted_tables_columns_and_bad_parameters() -> None:
    cb = ContextBuilder(include_live_db=False)
    valid_ctx_resp = LLMResponse(
        content=json.dumps(
            {
                "selected_tables": ["daily_sales", "outlets"],
                "selected_columns": {
                    "daily_sales": ["tenant_id", "outlet_id", "net_sales", "sale_date"],
                    "outlets": ["tenant_id", "id", "outlet_code", "outlet_name"],
                },
                "selected_relationships": ["fk_daily_sales_tenant_outlet"],
                "aggregation_grain": "grouped_by_outlet",
                "blocking_ambiguities": [],
                "non_blocking_assumptions": [],
                "reasoning": "valid selection",
            }
        ),
        model_name="mock-v1",
        provider_name="mock",
    )

    # 1. SQL tries to reference disallowed table `tenants`
    hallucinated_table_provider = MockLLMProvider(
        scripted_responses=[
            valid_ctx_resp,
            LLMResponse(
                content=json.dumps(
                    {
                        "interpreted_intent": "net sales",
                        "sql_query": "SELECT t.name, SUM(ds.net_sales) FROM daily_sales ds JOIN tenants t ON t.id = ds.tenant_id WHERE ds.tenant_id = :tenant_id GROUP BY t.name",
                        "parameters": {},
                        "used_tables": ["daily_sales"],
                        "used_columns": {"daily_sales": ["tenant_id", "net_sales"]},
                        "explanation": "bad",
                        "assumptions": [],
                    }
                ),
                model_name="mock-v1",
                provider_name="mock",
            ),
        ]
    )
    with pytest.raises(SchemaGroundingError, match="not permitted"):
        DynamicSQLPipeline(
            context_provider=hallucinated_table_provider,
            context_builder=cb,
            analysis_mode="two_call",
        ).generate(
            "What are net sales by outlet in October 2026?"
        )

    # 2. SQL references hallucinated column `secret_col` on `daily_sales`
    hallucinated_col_provider = MockLLMProvider(
        scripted_responses=[
            valid_ctx_resp,
            LLMResponse(
                content=json.dumps(
                    {
                        "interpreted_intent": "net sales",
                        "sql_query": "SELECT ds.secret_col FROM daily_sales ds WHERE ds.tenant_id = :tenant_id",
                        "parameters": {},
                        "used_tables": ["daily_sales"],
                        "used_columns": {"daily_sales": ["tenant_id", "net_sales"]},
                        "explanation": "bad",
                        "assumptions": [],
                    }
                ),
                model_name="mock-v1",
                provider_name="mock",
            ),
        ]
    )
    with pytest.raises(SchemaGroundingError, match="daily_sales.secret_col"):
        DynamicSQLPipeline(
            context_provider=hallucinated_col_provider,
            context_builder=cb,
            analysis_mode="two_call",
        ).generate(
            "What are net sales by outlet in October 2026?"
        )

    # 3. Model puts 'tenant_id' into parameters instead of keeping it server-bound
    tenant_param_provider = MockLLMProvider(
        scripted_responses=[
            valid_ctx_resp,
            LLMResponse(
                content=json.dumps(
                    {
                        "interpreted_intent": "net sales",
                        "sql_query": "SELECT SUM(ds.net_sales) FROM daily_sales ds WHERE ds.tenant_id = :tenant_id",
                        "parameters": {"tenant_id": "00000000-0000-0000-0000-000000000000"},
                        "used_tables": ["daily_sales"],
                        "used_columns": {"daily_sales": ["tenant_id", "net_sales"]},
                        "explanation": "bad",
                        "assumptions": [],
                    }
                ),
                model_name="mock-v1",
                provider_name="mock",
            ),
        ]
    )
    with pytest.raises(InvalidModelOutputError, match="tenant_id"):
        DynamicSQLPipeline(
            context_provider=tenant_param_provider,
            context_builder=cb,
            analysis_mode="two_call",
        ).generate(
            "What are net sales by outlet in October 2026?"
        )

    # 4. Malformed JSON from Call 2 and Provider timeout failure
    malformed_sql_provider = MockLLMProvider(
        scripted_responses=[
            valid_ctx_resp,
            LLMResponse(content="{bad json", model_name="mock-v1", provider_name="mock"),
        ]
    )
    with pytest.raises(InvalidModelOutputError):
        DynamicSQLPipeline(
            context_provider=malformed_sql_provider,
            context_builder=cb,
            analysis_mode="two_call",
        ).generate(
            "What are net sales by outlet in October 2026?"
        )

    timeout_provider = MockLLMProvider(
        scripted_responses=[
            valid_ctx_resp,
            ProviderTimeoutError("SQL timeout", provider_name="mock", model_name="mock-v1"),
        ]
    )
    with pytest.raises(ProviderExecutionError, match="SQL timeout"):
        DynamicSQLPipeline(
            context_provider=timeout_provider,
            context_builder=cb,
            analysis_mode="two_call",
        ).generate(
            "What are net sales by outlet in October 2026?"
        )

    # 5. Parameter mismatch and multi-statement / non-SELECT rejection
    missing_param_provider = MockLLMProvider(
        scripted_responses=[
            valid_ctx_resp,
            LLMResponse(
                content=json.dumps(
                    {
                        "interpreted_intent": "net sales",
                        "sql_query": "SELECT SUM(ds.net_sales) FROM daily_sales ds WHERE ds.tenant_id = :tenant_id AND ds.sale_date >= :start_date",
                        "parameters": {},
                        "used_tables": ["daily_sales"],
                        "used_columns": {"daily_sales": ["tenant_id", "net_sales", "sale_date"]},
                        "explanation": "missing param value",
                        "assumptions": [],
                    }
                ),
                model_name="mock-v1",
                provider_name="mock",
            ),
        ]
    )
    with pytest.raises(InvalidModelOutputError, match="bind parameter mismatch"):
        DynamicSQLPipeline(
            context_provider=missing_param_provider,
            context_builder=cb,
            analysis_mode="two_call",
        ).generate(
            "What are net sales by outlet in October 2026?"
        )

    dml_provider = MockLLMProvider(
        scripted_responses=[
            valid_ctx_resp,
            LLMResponse(
                content=json.dumps(
                    {
                        "interpreted_intent": "bad dml",
                        "sql_query": "DELETE FROM daily_sales WHERE tenant_id = :tenant_id",
                        "parameters": {},
                        "used_tables": ["daily_sales"],
                        "used_columns": {"daily_sales": ["tenant_id"]},
                        "explanation": "dml attempt",
                        "assumptions": [],
                    }
                ),
                model_name="mock-v1",
                provider_name="mock",
            ),
        ]
    )
    with pytest.raises(InvalidModelOutputError, match="SELECT or WITH"):
        DynamicSQLPipeline(
            context_provider=dml_provider,
            context_builder=cb,
            analysis_mode="two_call",
        ).generate(
            "What are net sales by outlet in October 2026?"
        )
