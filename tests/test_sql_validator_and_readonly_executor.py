"""Tests for SQLGlot AST security validator and restricted ReadOnlyPostgreSQLExecutor."""

from __future__ import annotations

import uuid
from unittest.mock import MagicMock

import pytest

from backend.app.analytics_engine.context import ContextBuilder, SchemaCatalogBuilder
from backend.app.analytics_engine.execution import (
    ExecutionConfig,
    ReadOnlyConfigurationError,
    ReadOnlyExecutionError,
    ReadOnlyPostgreSQLExecutor,
    SQLAstValidator,
    SQLValidationError,
)
from backend.app.analytics_engine.generation import ContextAnalyzer, QuestionAnalyzer
from backend.app.analytics_engine.providers import MockLLMProvider


def _build_validator() -> SQLAstValidator:
    catalog = SchemaCatalogBuilder().build(include_live_db=False)
    return SQLAstValidator(catalog)


def _analyze_context(question: str):
    cb = ContextBuilder(include_live_db=False)
    qa = QuestionAnalyzer().analyze(question)
    return ContextAnalyzer(cb, MockLLMProvider()).analyze(qa)


def test_sqlglot_validator_accepts_complex_cte_window_and_injects_limit() -> None:
    validator = _build_validator()
    ctx = _analyze_context(
        "Show the top 5 outlets by net sales in October 2026, with a breakdown by sales channel."
    )
    sql = """
    WITH top_outlets AS (
        SELECT
            ds.tenant_id,
            ds.outlet_id,
            SUM(ds.net_sales) AS total_outlet_net_sales
        FROM daily_sales ds
        WHERE ds.tenant_id = :tenant_id
          AND ds.sale_date >= :start_date
          AND ds.sale_date < :end_date
        GROUP BY ds.tenant_id, ds.outlet_id
        ORDER BY total_outlet_net_sales DESC
        LIMIT :top_n
    )
    SELECT
        o.outlet_code,
        o.outlet_name,
        ds.channel,
        SUM(ds.net_sales)::NUMERIC(14, 2) AS channel_net_sales,
        RANK() OVER (ORDER BY t.total_outlet_net_sales DESC) AS outlet_rank
    FROM top_outlets t
    JOIN outlets o ON o.tenant_id = t.tenant_id AND o.id = t.outlet_id
    JOIN daily_sales ds ON ds.tenant_id = o.tenant_id AND ds.outlet_id = o.id
    WHERE ds.tenant_id = :tenant_id
      AND ds.sale_date >= :start_date
      AND ds.sale_date < :end_date
    GROUP BY o.outlet_code, o.outlet_name, ds.channel, t.total_outlet_net_sales
    ORDER BY t.total_outlet_net_sales DESC, channel_net_sales DESC
    """
    report = validator.validate(
        sql,
        parameters={"start_date": "2026-10-01", "end_date": "2026-11-01", "top_n": 5},
        analyzed_context=ctx,
    )
    assert report.valid is True
    assert report.limit_injected is True
    assert report.limit_applied == 500
    assert report.tenant_scoping_verified is True
    assert report.referenced_tables == ["daily_sales", "outlets"]
    assert ":tenant_id" in report.normalized_sql
    assert "LIMIT 500" in report.normalized_sql


@pytest.mark.parametrize(
    "bad_sql",
    [
        "INSERT INTO outlets (id, tenant_id, outlet_code, outlet_name) VALUES ('1', :tenant_id, 'X', 'Y')",
        "UPDATE daily_sales SET net_sales = 0 WHERE tenant_id = :tenant_id",
        "DELETE FROM daily_sales WHERE tenant_id = :tenant_id",
        "DROP TABLE daily_sales",
        "ALTER TABLE outlets ADD COLUMN x TEXT",
        "TRUNCATE TABLE daily_sales",
        "SELECT net_sales FROM daily_sales WHERE tenant_id = :tenant_id; SELECT 1",
        "SELECT * INTO temp_out FROM outlets WHERE tenant_id = :tenant_id",
        "WITH d AS (DELETE FROM daily_sales WHERE tenant_id = :tenant_id RETURNING *) SELECT * FROM d",
        "SELECT o.outlet_code FROM outlets o WHERE o.tenant_id = :tenant_id FOR UPDATE",
        "SELECT pg_sleep(5), o.outlet_code FROM outlets o WHERE o.tenant_id = :tenant_id",
        "SELECT current_user, o.outlet_code FROM outlets o WHERE o.tenant_id = :tenant_id",
    ],
)
def test_sqlglot_validator_rejects_dml_ddl_multi_and_unsafe_constructs(bad_sql: str) -> None:
    validator = _build_validator()
    with pytest.raises(SQLValidationError):
        validator.validate(bad_sql)


def test_sqlglot_validator_rejects_tenant_bypasses_restricted_tables_and_param_mismatch() -> None:
    validator = _build_validator()
    ctx = _analyze_context("What are net sales by outlet and channel in October 2026?")

    # 1. Hardcoded UUID instead of :tenant_id
    with pytest.raises(SQLValidationError, match="tenant_id"):
        validator.validate(
            "SELECT ds.net_sales FROM daily_sales ds WHERE ds.tenant_id = '983133e4-6885-4380-b491-a8855c092b3c'",
            analyzed_context=ctx,
        )

    # 2. OR 1=1 tautology bypassing WHERE conjuncts
    with pytest.raises(SQLValidationError, match="Tenant isolation"):
        validator.validate(
            "SELECT ds.net_sales FROM daily_sales ds WHERE ds.tenant_id = :tenant_id OR 1 = 1",
            analyzed_context=ctx,
        )

    # 3. Missing tenant_id in LEFT JOIN table
    with pytest.raises(SQLValidationError, match="Tenant isolation"):
        validator.validate(
            "SELECT o.outlet_code, ds.net_sales FROM outlets o LEFT JOIN daily_sales ds ON ds.outlet_id = o.id WHERE o.tenant_id = :tenant_id",
            analyzed_context=ctx,
        )

    # 4. Restricted table 'tenants' or system catalog
    with pytest.raises(SQLValidationError):
        validator.validate("SELECT t.name FROM tenants t")
    with pytest.raises(SQLValidationError):
        validator.validate(
            "SELECT r.rolname FROM pg_catalog.pg_roles r",
            analyzed_context=ctx,
        )

    # 5. Table outside AnalyzedContext
    with pytest.raises(SQLValidationError, match="not in AnalyzedContext"):
        validator.validate(
            "SELECT ba.account_name FROM bank_accounts ba WHERE ba.tenant_id = :tenant_id",
            analyzed_context=ctx,
        )

    # 6. Caller supplies 'tenant_id' in parameters OR misses a query parameter
    with pytest.raises(SQLValidationError, match="tenant_id"):
        validator.validate(
            "SELECT ds.net_sales FROM daily_sales ds WHERE ds.tenant_id = :tenant_id",
            parameters={"tenant_id": "983133e4-6885-4380-b491-a8855c092b3c"},
            analyzed_context=ctx,
        )
    with pytest.raises(SQLValidationError, match="Parameter mismatch"):
        validator.validate(
            "SELECT ds.net_sales FROM daily_sales ds WHERE ds.tenant_id = :tenant_id AND ds.sale_date >= :start_date",
            parameters={},
            analyzed_context=ctx,
        )

    # 7. LIMIT > 500 gets clamped down cleanly
    clamped = validator.validate(
        "SELECT o.outlet_code FROM outlets o WHERE o.tenant_id = :tenant_id LIMIT 2000",
        analyzed_context=ctx,
    )
    assert clamped.limit_applied == 500
    assert "LIMIT 500" in clamped.normalized_sql

    # 8. CTE spoofing tenant_id via literal/cast MUST NOT bypass physical tenant filtering
    with pytest.raises(SQLValidationError, match="Tenant isolation"):
        validator.validate(
            """
            WITH fake AS (
                SELECT '11111111-1111-1111-1111-111111111111'::uuid AS tenant_id, o.id
                FROM outlets o
                WHERE o.tenant_id = :tenant_id
            )
            SELECT ds.net_sales
            FROM fake f
            INNER JOIN daily_sales ds ON ds.tenant_id = f.tenant_id
            """,
            analyzed_context=ctx,
        )

    # 9. Decimal or invalid LIMIT rejected cleanly
    with pytest.raises(SQLValidationError, match="integer"):
        validator.validate(
            "SELECT o.outlet_code FROM outlets o WHERE o.tenant_id = :tenant_id LIMIT 5.5",
            analyzed_context=ctx,
        )
    with pytest.raises(SQLValidationError, match="integer"):
        validator.validate(
            "SELECT o.outlet_code FROM outlets o WHERE o.tenant_id = :tenant_id LIMIT :lim",
            parameters={"lim": True},
            analyzed_context=ctx,
        )

    # 10. INNER JOIN ON qualified `alias.tenant_id = :tenant_id` is permitted, whereas
    #     LEFT JOIN ON `:tenant_id` or INNER JOIN ON `... OR 1 = 1` remains rejected.
    inner_scoped = validator.validate(
        """
        WITH top_outlets AS (
            SELECT ds.outlet_id, SUM(ds.net_sales) AS entity_total
            FROM daily_sales ds
            WHERE ds.tenant_id = :tenant_id
            GROUP BY ds.outlet_id
            ORDER BY entity_total DESC
            LIMIT :limit
        )
        SELECT o.outlet_name, ds.channel, SUM(ds.net_sales) AS channel_net_sales, t.entity_total
        FROM top_outlets t
        INNER JOIN outlets o ON o.tenant_id = :tenant_id AND o.id = t.outlet_id
        INNER JOIN daily_sales ds ON ds.tenant_id = :tenant_id AND ds.outlet_id = t.outlet_id
        GROUP BY o.outlet_name, ds.channel, t.entity_total
        """,
        parameters={"limit": 5},
        analyzed_context=ctx,
    )
    assert inner_scoped.tenant_scoping_verified is True

    with pytest.raises(SQLValidationError, match="Tenant isolation"):
        validator.validate(
            "SELECT o.outlet_name, ds.net_sales FROM outlets o "
            "LEFT JOIN daily_sales ds ON ds.tenant_id = :tenant_id AND ds.outlet_id = o.id "
            "WHERE o.tenant_id = :tenant_id",
            analyzed_context=ctx,
        )

    with pytest.raises(SQLValidationError, match="Tenant isolation"):
        validator.validate(
            "SELECT o.outlet_name, ds.net_sales FROM outlets o "
            "INNER JOIN daily_sales ds ON (ds.tenant_id = :tenant_id OR 1 = 1) "
            "WHERE o.tenant_id = :tenant_id",
            analyzed_context=ctx,
        )


def test_readonly_executor_credential_guards_and_execution_controls(monkeypatch) -> None:
    monkeypatch.setattr(
        "backend.app.analytics_engine.execution.readonly_executor.load_dotenv",
        lambda **kwargs: False,
    )
    monkeypatch.delenv("READONLY_DATABASE_URL", raising=False)
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://restromind_app:pw@localhost:5434/restromind_dev")

    with pytest.raises(ReadOnlyConfigurationError, match="READONLY_DATABASE_URL is not set"):
        ReadOnlyPostgreSQLExecutor()

    monkeypatch.setenv("READONLY_DATABASE_URL", "postgresql+psycopg://restromind_app:pw@localhost:5434/restromind_dev")
    with pytest.raises(ReadOnlyConfigurationError, match="differ from DATABASE_URL"):
        ReadOnlyPostgreSQLExecutor()

    monkeypatch.setenv("READONLY_DATABASE_URL", "postgresql+psycopg://postgres:pw@localhost:5434/restromind_dev")
    with pytest.raises(ReadOnlyConfigurationError, match="restricted role"):
        ReadOnlyPostgreSQLExecutor()

    # Verify TX READ ONLY, statement_timeout, row capping, trusted tenant binding, and rollback
    executed_sql: list[tuple[str, dict | None]] = []
    role_mapping = {
        "role_name": "restromind_ro",
        "tx_read_only": "on",
        "is_superuser": False,
        "bypass_rls": False,
        "owns_public_tables": False,
    }

    class _FakeResult:
        def __init__(self, sql_str: str):
            self._sql = sql_str

        def fetchone(self):
            return MagicMock(_mapping=role_mapping)

        def keys(self):
            return ["outlet_code", "net_sales"]

        def fetchmany(self, size: int):
            # Return max_rows + 1 rows to verify truncation when config.max_rows=2
            return [("BLR01", "100.00"), ("BLR02", "200.00"), ("BLR03", "300.00")][:size]

    tx_mock = MagicMock()
    conn_mock = MagicMock()
    conn_mock.__enter__.return_value = conn_mock
    conn_mock.begin.return_value.__enter__.return_value = tx_mock

    def _fake_execute(stmt, params=None):
        sql_s = str(stmt)
        executed_sql.append((sql_s, params))
        return _FakeResult(sql_s)

    conn_mock.execute.side_effect = _fake_execute
    engine_mock = MagicMock()
    engine_mock.connect.return_value = conn_mock

    executor = ReadOnlyPostgreSQLExecutor(
        config=ExecutionConfig(timeout_ms=10_000, max_rows=2),
        engine=engine_mock,
    )
    validator = _build_validator()
    report = validator.validate(
        "SELECT o.outlet_code FROM outlets o WHERE o.tenant_id = :tenant_id",
        config=ExecutionConfig(timeout_ms=10_000, max_rows=2),
    )

    tenant_uuid = uuid.UUID("983133e4-6885-4380-b491-a8855c092b3c")
    res = executor.execute(
        report,
        trusted_tenant_id=tenant_uuid,
        parameters={"tenant_id": "11111111-1111-1111-1111-111111111111"},  # Attempt override
    )

    assert res.status == "success"
    assert res.database_role == "restromind_ro"
    assert res.read_only_verified is True
    assert res.row_count == 2
    assert res.truncated_to_limit is True
    assert any("SET TRANSACTION READ ONLY" in s for s, _ in executed_sql)
    assert any("SET LOCAL statement_timeout = 10000" in s for s, _ in executed_sql)
    query_calls = [(s, p) for s, p in executed_sql if "FROM outlets" in s]
    assert len(query_calls) == 1
    assert query_calls[0][1]["tenant_id"] == str(tenant_uuid)  # Overridden cleanly with trusted ID
    assert tx_mock.rollback.called

    # Unvalidated report cannot run
    bad_report = report.model_copy(update={"valid": False})
    with pytest.raises(ReadOnlyExecutionError):
        executor.execute(bad_report, trusted_tenant_id=tenant_uuid)
