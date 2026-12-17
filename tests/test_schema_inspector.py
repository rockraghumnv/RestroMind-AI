"""Tests for read-only SchemaInspector (SQLAlchemy metadata and live PostgreSQL)."""

from __future__ import annotations

from unittest.mock import MagicMock

from backend.app.analytics_engine.context.schema_inspector import SchemaInspector
from backend.app.database import Base


def test_sqlalchemy_metadata_discovers_all_15_tables_offline() -> None:
    inspector = SchemaInspector()
    snapshot = inspector.inspect(include_live_db=False)

    expected_tables = set(Base.metadata.tables.keys())
    assert len(expected_tables) == 15
    assert set(snapshot.tables.keys()) == expected_tables
    assert snapshot.source_mode == "sqlalchemy_metadata"
    assert snapshot.live_db_inspected is False
    assert snapshot.fingerprint

    for tname, table in Base.metadata.tables.items():
        insp_table = snapshot.tables[tname]
        assert tuple(c.name for c in insp_table.columns) == tuple(
            c.name for c in table.columns
        )
        assert insp_table.has_tenant_id == ("tenant_id" in table.c)


def test_live_postgres_inspection_matches_sqlalchemy_metadata() -> None:
    inspector = SchemaInspector()
    snapshot = inspector.inspect(include_live_db=True)

    assert snapshot.live_db_inspected is True
    assert snapshot.source_mode == "sqlalchemy_plus_postgres"
    assert snapshot.drift_report is not None
    assert snapshot.drift_report.in_sync is True
    assert snapshot.drift_report.missing_in_db == ()
    assert snapshot.drift_report.extra_in_db == ()
    assert snapshot.drift_report.column_mismatches == ()
    assert snapshot.drift_report.fk_mismatches == ()
    assert snapshot.drift_report.index_mismatches == ()
    assert snapshot.tables["daily_sales"].columns[0].pg_type is not None


def test_missing_database_connectivity_falls_back_cleanly() -> None:
    failing_engine = MagicMock()
    failing_engine.connect.side_effect = RuntimeError("connection refused")
    # sqlalchemy.inspect(failing_engine) raises NoInspectionAvailable or triggers error
    inspector = SchemaInspector()
    snapshot = inspector.inspect(include_live_db=True, engine=failing_engine)

    assert snapshot.live_db_inspected is False
    assert snapshot.source_mode == "sqlalchemy_metadata"
    assert snapshot.live_db_error is not None
    assert len(snapshot.tables) == 15


def test_fingerprint_is_deterministic_across_runs() -> None:
    inspector = SchemaInspector()
    s1 = inspector.inspect(include_live_db=False)
    s2 = inspector.inspect(include_live_db=False)
    assert s1.fingerprint == s2.fingerprint
