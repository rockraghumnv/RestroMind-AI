"""Dedicated read-only PostgreSQL executor enforcing role, timeout, TX, and row caps."""

from __future__ import annotations

import logging
import os
import time
import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from dotenv import load_dotenv
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.exc import DBAPIError, SQLAlchemyError

from ...database.connection import normalize_database_url
from .exceptions import ReadOnlyConfigurationError, ReadOnlyExecutionError
from .models import ExecutionConfig, SQLExecutionResult, SQLValidationReport

logger = logging.getLogger(__name__)

_DISALLOWED_ADMIN_ROLES: frozenset[str] = frozenset({"postgres", "restromind_app"})


def _extract_username_from_url(db_url: str) -> str:
    scheme_sep = "://"
    if scheme_sep not in db_url:
        return ""
    rest = db_url.split(scheme_sep, 1)[1]
    authority = rest.split("/", 1)[0]
    if "@" not in authority:
        return ""
    userinfo = authority.rsplit("@", 1)[0]
    return userinfo.split(":", 1)[0].strip().lower()


def _serialize_cell(value: Any) -> Any:
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, uuid.UUID):
        return str(value)
    return value


class ReadOnlyPostgreSQLExecutor:
    """Executes ONLY SQLGlot-validated queries through the restricted read-only PostgreSQL role."""

    def __init__(
        self,
        *,
        readonly_database_url: str | None = None,
        config: ExecutionConfig | None = None,
        engine: Engine | None = None,
        enforce_separate_role: bool = True,
    ) -> None:
        self._config = config or ExecutionConfig()
        self._enforce_separate_role = enforce_separate_role
        self._owns_engine = engine is None
        if engine is not None:
            self._engine = engine
            self._configured_url = "[injected-engine]"
            return

        load_dotenv(override=False)
        raw_ro = (readonly_database_url or os.getenv("READONLY_DATABASE_URL") or "").strip()
        if not raw_ro:
            raise ReadOnlyConfigurationError(
                "READONLY_DATABASE_URL is not set. Create the restricted read-only PostgreSQL role and set READONLY_DATABASE_URL in .env."
            )

        normalized_ro = normalize_database_url(raw_ro)
        raw_app = (os.getenv("DATABASE_URL") or "").strip()
        if enforce_separate_role:
            if raw_app and normalized_ro == normalize_database_url(raw_app):
                raise ReadOnlyConfigurationError(
                    "READONLY_DATABASE_URL must differ from DATABASE_URL; do not use application write credentials for generated SQL execution."
                )

            username = _extract_username_from_url(normalized_ro)
            if username in _DISALLOWED_ADMIN_ROLES:
                raise ReadOnlyConfigurationError(
                    f"READONLY_DATABASE_URL must use a dedicated restricted role, never {username!r}."
                )
        else:
            logger.warning(
                "EXPLICIT DEV OPT-IN: enforce_separate_role=False; relying on SQLGlot AST validation, SET TRANSACTION READ ONLY, statement_timeout, and rollback."
            )

        self._configured_url = normalized_ro
        self._engine = create_engine(
            normalized_ro,
            pool_pre_ping=True,
            future=True,
        )

    @property
    def config(self) -> ExecutionConfig:
        return self._config

    def close(self) -> None:
        """Dispose the owned SQLAlchemy engine pool cleanly."""
        if self._owns_engine:
            self._engine.dispose()

    def __enter__(self) -> "ReadOnlyPostgreSQLExecutor":
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    def _inspect_and_validate_tx_role(self, conn: Any) -> dict[str, Any]:
        role_row = conn.execute(
            text(
                """
                SELECT
                    current_user AS role_name,
                    pg_catalog.current_setting('transaction_read_only') AS tx_read_only,
                    r.rolsuper AS is_superuser,
                    r.rolbypassrls AS bypass_rls,
                    EXISTS (
                        SELECT 1
                        FROM pg_catalog.pg_tables t
                        WHERE t.schemaname = 'public'
                          AND t.tableowner = current_user
                    ) AS owns_public_tables
                FROM pg_catalog.pg_roles r
                WHERE r.rolname = current_user
                """
            )
        ).fetchone()
        if role_row is None:
            raise ReadOnlyConfigurationError("Unable to inspect current_user in pg_roles.")

        info = dict(role_row._mapping)
        role_name = str(info["role_name"]).lower()
        if info["tx_read_only"] != "on":
            raise ReadOnlyConfigurationError("PostgreSQL failed to activate READ ONLY transaction mode.")
        if info["is_superuser"] or info["bypass_rls"]:
            raise ReadOnlyConfigurationError(
                f"Role {role_name!r} has excessive privileges (super={info['is_superuser']}, bypassrls={info['bypass_rls']})."
            )
        if self._enforce_separate_role:
            if role_name in _DISALLOWED_ADMIN_ROLES:
                raise ReadOnlyConfigurationError(
                    f"Connected role {role_name!r} is disallowed for analytics execution."
                )
            if info["owns_public_tables"]:
                raise ReadOnlyConfigurationError(
                    f"Role {role_name!r} must not own public application tables."
                )
        return info

    def verify_readonly_role(self) -> dict[str, Any]:
        """Verify live PostgreSQL role restrictions, ownership boundaries, and READ ONLY mode."""
        try:
            with self._engine.connect() as conn:
                with conn.begin() as tx:
                    try:
                        conn.execute(text("SET TRANSACTION READ ONLY"))
                        return self._inspect_and_validate_tx_role(conn)
                    finally:
                        tx.rollback()
        except ReadOnlyConfigurationError:
            raise
        except SQLAlchemyError as exc:
            raise ReadOnlyConfigurationError(
                f"Failed to verify read-only PostgreSQL role connectivity: {type(exc).__name__}"
            ) from exc

    def execute(
        self,
        validation_report: SQLValidationReport,
        *,
        trusted_tenant_id: uuid.UUID,
        parameters: dict[str, Any] | None = None,
    ) -> SQLExecutionResult:
        """Execute a validated read-only SQL query using server-bound tenant_id."""
        if not validation_report.valid:
            raise ReadOnlyExecutionError("Refusing to execute an unvalidated SQL query.")
        if not isinstance(trusted_tenant_id, uuid.UUID):
            raise ReadOnlyConfigurationError("trusted_tenant_id must be a valid UUID.")

        caller_params = dict(parameters or {})
        caller_params.pop("tenant_id", None)  # Never trust model/caller tenant_id
        exec_params: dict[str, Any] = {
            **caller_params,
            "tenant_id": str(trusted_tenant_id),
        }

        role_name: str | None = None
        t0 = time.perf_counter()
        try:
            with self._engine.connect() as conn:
                with conn.begin() as tx:
                    try:
                        conn.execute(text("SET TRANSACTION READ ONLY"))
                        conn.execute(
                            text(f"SET LOCAL statement_timeout = {int(self._config.timeout_ms)}")
                        )
                        role_info = self._inspect_and_validate_tx_role(conn)
                        role_name = str(role_info["role_name"])
                        result_proxy = conn.execute(
                            text(validation_report.normalized_sql),
                            exec_params,
                        )
                        col_names = list(result_proxy.keys())
                        fetched = result_proxy.fetchmany(self._config.max_rows + 1)
                        truncated = len(fetched) > self._config.max_rows
                        capped_rows = fetched[: self._config.max_rows]
                        rows = [
                            {
                                col_names[idx]: _serialize_cell(val)
                                for idx, val in enumerate(row)
                            }
                            for row in capped_rows
                        ]
                    finally:
                        tx.rollback()
        except ReadOnlyConfigurationError:
            raise
        except DBAPIError as exc:
            duration_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            err_msg = str(getattr(exc, "orig", exc)).split("\n")[0]
            logger.warning(
                "Read-only query failed role=%s duration_ms=%.2f error=%s",
                role_name,
                duration_ms,
                err_msg,
            )
            return SQLExecutionResult(
                status="failed",
                execution_duration_ms=duration_ms,
                database_role=role_name,
                read_only_verified=True,
                error=err_msg,
            )
        except SQLAlchemyError as exc:
            duration_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            return SQLExecutionResult(
                status="failed",
                execution_duration_ms=duration_ms,
                database_role=role_name,
                read_only_verified=True,
                error=type(exc).__name__,
            )

        duration_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        logger.info(
            "Read-only SQL executed role=%s rows=%d duration_ms=%.2f",
            role_name,
            len(rows),
            duration_ms,
        )
        return SQLExecutionResult(
            status="success",
            columns=col_names,
            rows=rows,
            row_count=len(rows),
            truncated_to_limit=truncated,
            execution_duration_ms=duration_ms,
            database_role=role_name,
            read_only_verified=True,
            error=None,
        )
