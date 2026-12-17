"""Offline tests for free-tier optimizations: local cache, compact prompts, 1-call mode, and retry scoping."""

from __future__ import annotations

import json
from types import SimpleNamespace

from google.genai import errors as genai_errors

from backend.app.analytics_engine.context import ContextBuilder
from backend.app.analytics_engine.generation import (
    ContextAnalyzer,
    DynamicSQLPipeline,
    QuestionAnalyzer,
    SchemaVersionLocalCache,
    build_sql_generation_messages,
)
from backend.app.analytics_engine.providers import (
    GeminiProvider,
    MockLLMProvider,
    ModelConfig,
    RetryPolicy,
)


def test_schema_version_local_cache_invalidates_on_version_change() -> None:
    cache = SchemaVersionLocalCache(max_entries=4)
    cache.set("v1", "q1", {"tables": ["daily_sales"]})
    assert cache.get("v1", "q1") == {"tables": ["daily_sales"]}
    assert cache.get("v2", "q1") is None

    # Changing version clears prior entries cleanly
    cleared = cache.invalidate_on_version_change("v2")
    assert cleared is True
    assert cache.get("v1", "q1") is None
    assert cache.stats()["active_schema_version"] == "v2"
    assert cache.stats()["entries"] == 0


def test_prompt_compaction_removes_whitespace_duplicates_and_irrelevant_warnings() -> None:
    cb = ContextBuilder(include_live_db=False)
    qa = QuestionAnalyzer()
    analyzer = ContextAnalyzer(cb, local_cache=SchemaVersionLocalCache())

    q_str = "Compare outlet-wise net sales, purchase invoice totals, and petty cash expenses for October 2026."
    analysis = qa.analyze(q_str)
    ctx = analyzer.analyze_local(analysis)

    # Confirm noisy cash-handling and bank warnings were pruned cleanly
    warn_text = " ".join(ctx.warnings).lower()
    assert "cash-handling accounts" not in warn_text
    assert "payment_ref" not in warn_text

    msgs = build_sql_generation_messages(q_str, analysis, ctx)
    user_msg = msgs[1].content
    # Compact JSON avoids indentation whitespace bloat and removes redundant question fields
    assert "\n  " not in user_msg
    assert '"original_question"' not in user_msg
    assert '"user_question"' not in user_msg
    assert "top N entities" in msgs[0].content or "entity_total DESC" in msgs[0].content


def test_one_call_mode_matches_two_call_context_on_four_questions_and_blocks_ambiguity() -> None:
    cb = ContextBuilder(include_live_db=False)
    shared_cache = SchemaVersionLocalCache()
    mock_1call = MockLLMProvider()
    pipeline_1call = DynamicSQLPipeline(
        context_provider=mock_1call,
        context_builder=cb,
        analysis_mode="one_call",
        local_cache=shared_cache,
    )

    mock_2call = MockLLMProvider()
    pipeline_2call = DynamicSQLPipeline(
        context_provider=mock_2call,
        context_builder=cb,
        analysis_mode="two_call",
    )

    questions = [
        "Show total net sales for each outlet in October 2026, ordered from highest to lowest.",
        "Show the top 5 outlets by net sales in October 2026, with a breakdown by sales channel.",
        "Which Swiggy and Zomato payouts in October 2026 are pending or have short receipts? Show outlet, aggregator, expected amount, received amount, difference, and settlement status.",
        "Compare outlet-wise net sales, purchase invoice totals, and petty cash expenses for October 2026. Show the three amounts side by side and rank outlets by net sales.",
    ]

    for q in questions:
        r1 = pipeline_1call.generate(q)
        r2 = pipeline_2call.generate(q)
        assert r1.status == "success"
        assert set(r1.relevant_tables) == set(r2.relevant_tables)
        assert r1.metadata["aggregation_grain"] == r2.metadata["aggregation_grain"]
        assert r1.parameters == r2.parameters

    # 4 questions in 1-call mode used 4 LLM calls total instead of 8!
    assert len(mock_1call.call_history) == 4
    assert all(c.task_type == "sql_generation" for c in mock_1call.call_history)
    assert len(mock_2call.call_history) == 8

    # Ambiguous question in one-call mode triggers 0 LLM calls!
    before_calls = len(mock_1call.call_history)
    amb_res = pipeline_1call.generate("Show catering revenue and unpaid catering balances.")
    assert amb_res.status == "clarification_required"
    assert amb_res.sql_query is None
    assert len(mock_1call.call_history) == before_calls


def test_transient_retry_in_sql_step_does_not_repeat_successful_context_call() -> None:
    cb = ContextBuilder(include_live_db=False)
    ctx_decision = json.dumps(
        {
            "selected_tables": ["daily_sales", "outlets"],
            "selected_columns": {
                "daily_sales": ["tenant_id", "outlet_id", "net_sales", "sale_date"],
                "outlets": ["tenant_id", "id", "outlet_code", "outlet_name"],
            },
            "selected_relationships": ["fk_daily_sales_tenant_outlet"],
            "aggregation_grain": "single_table_grouped",
            "blocking_ambiguities": [],
            "non_blocking_assumptions": [],
            "reasoning": "ok",
        }
    )
    sql_draft = json.dumps(
        {
            "interpreted_intent": "net sales",
            "sql_query": "SELECT o.outlet_code, SUM(ds.net_sales) AS ns FROM daily_sales ds JOIN outlets o ON o.tenant_id = ds.tenant_id AND o.id = ds.outlet_id WHERE ds.tenant_id = :tenant_id GROUP BY o.outlet_code ORDER BY ns DESC",
            "parameters": {},
            "used_tables": ["daily_sales", "outlets"],
            "used_columns": {
                "daily_sales": ["tenant_id", "outlet_id", "net_sales"],
                "outlets": ["tenant_id", "outlet_code"],
            },
            "explanation": "ok",
            "assumptions": [],
        }
    )

    err_503 = genai_errors.APIError(503, {"error": {"message": "high demand"}})
    call_responses = [
        SimpleNamespace(text=ctx_decision, usage_metadata=SimpleNamespace(prompt_token_count=100, candidates_token_count=20, total_token_count=120)),
        err_503,
        SimpleNamespace(text=sql_draft, usage_metadata=SimpleNamespace(prompt_token_count=150, candidates_token_count=40, total_token_count=190)),
    ]

    class _SeqModels:
        def __init__(self, items):
            self.items = list(items)
            self.calls = 0

        def generate_content(self, *, model, contents, config):
            self.calls += 1
            item = self.items.pop(0)
            if isinstance(item, Exception):
                raise item
            return item

    fake_client = SimpleNamespace(models=_SeqModels(call_responses))
    provider = GeminiProvider(
        api_key="test-key-xyz",
        config=ModelConfig(provider_name="gemini", model_name="gemini-3.5-flash-lite"),
        client=fake_client,
        retry_policy=RetryPolicy(max_attempts=3, initial_delay_seconds=1.0, jitter_ratio=0.0),
        sleep_fn=lambda _: None,
    )
    res = DynamicSQLPipeline(
        context_provider=provider,
        sql_provider=provider,
        context_builder=cb,
        analysis_mode="two_call",
    ).generate("Show total net sales for each outlet in October 2026, ordered from highest to lowest.")

    assert res.status == "success"
    # Total SDK requests = 3 (1 context call + 2 SQL attempts). Context call was NOT repeated!
    assert fake_client.models.calls == 3
    assert len(provider.call_history) == 2
    assert provider.call_history[0]["schema_name"] == "ContextSelectionDecision"
    assert provider.call_history[0]["attempts"] == 1
    assert provider.call_history[1]["schema_name"] == "SQLGenerationDraft"
    assert provider.call_history[1]["attempts"] == 2


def test_q2_entity_first_ordering_and_q3_null_preservation_pass_sqlglot_validation() -> None:
    from backend.app.analytics_engine.execution import SQLAstValidator

    cb = ContextBuilder(include_live_db=False)
    validator = SQLAstValidator(cb.catalog)
    pipeline = DynamicSQLPipeline(
        context_provider=MockLLMProvider(),
        context_builder=cb,
        analysis_mode="one_call",
    )

    q2 = pipeline.generate(
        "Show the top 5 outlets by net sales in October 2026, with a breakdown by sales channel."
    )
    assert q2.status == "success"
    assert "ORDER BY t.entity_total_net_sales DESC, t.outlet_name ASC, channel_net_sales DESC, ds.channel ASC" in q2.sql_query
    assert q2.parameters.get("row_limit") == 5
    q2_val = validator.validate(
        q2.sql_query,
        parameters=q2.parameters,
    )
    assert q2_val.valid is True
    assert q2_val.tenant_scoping_verified is True

    q3 = pipeline.generate(
        "Which Swiggy and Zomato payouts in October 2026 are pending or have short receipts? Show outlet, aggregator, expected amount, received amount, difference, and settlement status."
    )
    assert q3.status == "success"
    assert "ap.amount_received IS NULL" in q3.sql_query
    assert "COALESCE(ap.amount_received" not in q3.sql_query
    assert "COALESCE(ap.difference" not in q3.sql_query
    q3_val = validator.validate(
        q3.sql_query,
        parameters=q3.parameters,
    )
    assert q3_val.valid is True
    assert q3_val.referenced_tables == ["aggregator_payouts", "outlets"]


def test_auto_mode_defaults_to_one_call_and_falls_back_when_insufficient(monkeypatch) -> None:
    cb = ContextBuilder(include_live_db=False)
    mock_auto = MockLLMProvider()
    pipeline = DynamicSQLPipeline(context_provider=mock_auto, context_builder=cb)
    assert pipeline.analysis_mode == "auto"

    # Standard unambiguous question uses 1-call local context resolution
    r1 = pipeline.generate("Show total net sales for each outlet in October 2026, ordered from highest to lowest.")
    assert r1.status == "success"
    assert len(mock_auto.call_history) == 1
    assert mock_auto.call_history[0].task_type == "sql_generation"

    # Simulated insufficient deterministic context (AMBIGUOUS_JOIN_PATH::) falls back to 2-call LLM analyzer
    from backend.app.analytics_engine.generation.models import AmbiguityItem

    orig_analyze_local = pipeline._context_analyzer.analyze_local

    def _ambiguous_join_local(q_analysis):
        ctx = orig_analyze_local(q_analysis)
        return ctx.model_copy(
            update={
                "blocking_ambiguities": [
                    AmbiguityItem(
                        code="AMBIGUOUS_JOIN_PATH::daily_sales_to_outlets",
                        message="Multiple join paths require LLM resolution.",
                        involved_tables=["daily_sales", "outlets"],
                        blocking=True,
                    )
                ]
            }
        )

    monkeypatch.setattr(pipeline._context_analyzer, "analyze_local", _ambiguous_join_local)
    before = len(mock_auto.call_history)
    r2 = pipeline.generate("What are net sales by outlet and channel in October 2026?")
    assert r2.status == "success"
    fallback_calls = mock_auto.call_history[before:]
    assert [c.task_type for c in fallback_calls] == ["context_analysis", "sql_generation"]
