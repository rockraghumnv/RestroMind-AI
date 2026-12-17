"""Tests for ContextBuilder payload determinism, structure, and offline operation."""

from __future__ import annotations

from unittest.mock import MagicMock

from backend.app.analytics_engine.context import (
    ContextBuilder,
    LLMContextPayload,
    RetrievalConfig,
)
from backend.app.analytics_engine.context.schema_catalog import SchemaCatalogBuilder
from backend.app.analytics_engine.context.schema_inspector import SchemaInspector


def test_context_builder_payload_structure_and_determinism() -> None:
    builder = ContextBuilder(include_live_db=False)
    p1: LLMContextPayload = builder.build_context("Compare purchases across outlets")
    p2: LLMContextPayload = builder.build_context("Compare purchases across outlets")

    assert p1.to_json() == p2.to_json()
    data = p1.to_dict()
    for required_key in (
        "schema_version",
        "question",
        "relevant_tables",
        "relevant_columns",
        "relationships",
        "business_definitions",
        "query_warnings",
        "ambiguities",
        "metadata",
    ):
        assert required_key in data

    assert data["metadata"]["sql_generation_enabled"] is False
    assert data["metadata"]["tenant_filter_required"] is True


def test_context_builder_works_when_database_unavailable() -> None:
    failing_engine = MagicMock()
    failing_engine.connect.side_effect = RuntimeError("DB down")
    catalog = SchemaCatalogBuilder(SchemaInspector()).build(
        include_live_db=True, engine=failing_engine
    )
    builder = ContextBuilder(catalog=catalog)
    payload = builder.build_context(
        "What are net sales by outlet and channel in October 2026?",
        config=RetrievalConfig(max_tables=3),
    )

    assert payload.metadata["live_db_inspected"] is False
    assert payload.metadata["source_mode"] == "sqlalchemy_metadata"
    table_names = [t["table_name"] for t in payload.relevant_tables]
    assert "daily_sales" in table_names
    assert "outlets" in table_names
