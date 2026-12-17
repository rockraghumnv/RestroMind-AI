"""Tests for SchemaCatalogBuilder and structured SchemaCatalog."""

from __future__ import annotations

from backend.app.analytics_engine.context.schema_catalog import SchemaCatalogBuilder
from backend.app.database import Base


def test_catalog_covers_all_tables_and_columns_without_warnings() -> None:
    catalog = SchemaCatalogBuilder().build(include_live_db=False)

    assert set(catalog.tables.keys()) == set(Base.metadata.tables.keys())
    assert catalog.consistency_warnings == ()

    for tname, sa_table in Base.metadata.tables.items():
        cat_table = catalog.tables[tname]
        assert set(cat_table.columns.keys()) == {c.name for c in sa_table.columns}
        for cname, sa_col in sa_table.c.items():
            cat_col = cat_table.columns[cname]
            assert cat_col.nullable == bool(sa_col.nullable)
            assert cat_col.primary_key == bool(sa_col.primary_key)
            assert cat_col.description
            assert cat_col.business_meaning


def test_tenant_scoping_and_query_permission_policy() -> None:
    catalog = SchemaCatalogBuilder().build(include_live_db=False)

    assert catalog.tables["tenants"].query_permitted is False
    assert catalog.tables["tenants"].tenant_scoping == "root_tenant_table"

    queryable = catalog.get_queryable_tables()
    assert "tenants" not in queryable
    assert len(queryable) == 14
    for tname, tbl in queryable.items():
        assert tbl.has_tenant_id is True, f"{tname} must have tenant_id"
        assert tbl.query_permitted is True


def test_schema_version_identical_offline_and_online() -> None:
    offline = SchemaCatalogBuilder().build(include_live_db=False)
    online = SchemaCatalogBuilder().build(include_live_db=True)

    assert offline.schema_version == online.schema_version
    assert online.live_db_inspected is True
    assert online.drift_report is not None and online.drift_report.in_sync is True
