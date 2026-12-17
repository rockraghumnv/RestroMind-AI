"""Tests for RelationshipMapper FK extraction, path finding, and ambiguity detection."""

from __future__ import annotations

from backend.app.analytics_engine.context.relationship_mapper import RelationshipMapper
from backend.app.analytics_engine.context.schema_catalog import SchemaCatalogBuilder
from backend.app.database import Base


def test_all_actual_foreign_keys_extracted() -> None:
    catalog = SchemaCatalogBuilder().build(include_live_db=False)
    mapper = RelationshipMapper(catalog)

    model_fk_count = sum(
        len(t.foreign_key_constraints) for t in Base.metadata.tables.values()
    )
    assert len(mapper.foreign_key_edges) == model_fk_count
    assert model_fk_count == 29

    ds_edges = {
        e.constraint_name: e for e in mapper.get_edges_for_table("daily_sales")
    }
    assert "fk_daily_sales_tenant_outlet" in ds_edges
    edge = ds_edges["fk_daily_sales_tenant_outlet"]
    assert edge.source_columns == ("tenant_id", "outlet_id")
    assert edge.target_columns == ("tenant_id", "id")
    assert edge.involves_tenant_identity is True
    assert edge.optional is False


def test_unrelated_tables_not_invented_as_fk_joins() -> None:
    catalog = SchemaCatalogBuilder().build(include_live_db=False)
    mapper = RelationshipMapper(catalog)

    # daily_sales and bank_statement_transactions intentionally have NO FK path
    res = mapper.find_join_paths("daily_sales", "bank_statement_transactions", max_hops=3)
    assert res.connected is False
    assert res.paths == ()

    # outlets and vendors have no 1-hop FK relationship
    ov = mapper.find_join_paths("outlets", "vendors", max_hops=1)
    assert ov.connected is False


def test_ambiguous_join_paths_are_detected() -> None:
    catalog = SchemaCatalogBuilder().build(include_live_db=False)
    mapper = RelationshipMapper(catalog)

    res = mapper.find_join_paths("outlets", "cash_upi_variances", max_hops=3)
    assert res.connected is True
    assert res.is_ambiguous is True
    assert len(res.paths) >= 2
    summaries = {p.summary for p in res.paths}
    assert "outlets -> cash_upi_variances" in summaries
    assert "outlets -> cash_handling_accounts -> cash_upi_variances" in summaries
    assert res.ambiguity_reason is not None


def test_curated_relationship_warnings_surface_for_risky_combinations() -> None:
    catalog = SchemaCatalogBuilder().build(include_live_db=False)
    mapper = RelationshipMapper(catalog)

    warnings = mapper.get_warnings_for_tables(
        {"outlets", "daily_sales", "purchase_invoices"}
    )
    ids = {w.warning_id for w in warnings}
    assert "MULTI_FACT_OUTLET_FANOUT" in ids
    assert "CK_BILL_TO_CONSOLIDATION" in ids
