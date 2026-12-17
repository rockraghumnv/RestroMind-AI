"""Read-only SQLAlchemy and PostgreSQL schema introspection utilities."""

from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import asdict, dataclass, field
from typing import Any

from sqlalchemy import Engine, MetaData, inspect as sa_inspect
from sqlalchemy.schema import CheckConstraint, UniqueConstraint

from backend.app.database import Base

# Ensure all ORM models are registered on Base.metadata when inspecting.
from backend.app.database import models as _registered_models  # noqa: F401

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ColumnInspection:
    """Introspected structural metadata for a single database column."""

    name: str
    sa_type: str
    pg_type: str | None
    nullable: bool
    primary_key: bool
    default_value: str | None
    is_tenant_key: bool
    is_foreign_key: bool


@dataclass(frozen=True)
class ForeignKeyInspection:
    """Introspected foreign-key constraint metadata."""

    constraint_name: str
    constrained_columns: tuple[str, ...]
    referred_schema: str
    referred_table: str
    referred_columns: tuple[str, ...]
    ondelete: str | None
    is_tenant_scoped: bool


@dataclass(frozen=True)
class UniqueConstraintInspection:
    """Introspected unique constraint metadata."""

    name: str
    columns: tuple[str, ...]
    nulls_not_distinct: bool = False


@dataclass(frozen=True)
class IndexInspection:
    """Introspected index metadata."""

    name: str
    columns: tuple[str, ...]
    unique: bool
    where_clause: str | None = None


@dataclass(frozen=True)
class TableInspection:
    """Introspected structural metadata for a database table."""

    name: str
    schema: str
    columns: tuple[ColumnInspection, ...]
    primary_key_columns: tuple[str, ...]
    foreign_keys: tuple[ForeignKeyInspection, ...]
    unique_constraints: tuple[UniqueConstraintInspection, ...]
    indexes: tuple[IndexInspection, ...]
    check_constraints: tuple[str, ...]
    has_tenant_id: bool
    tenant_fk_targets: tuple[str, ...]


@dataclass(frozen=True)
class SchemaDriftReport:
    """Comparison summary between SQLAlchemy metadata and live PostgreSQL."""

    in_sync: bool
    missing_in_db: tuple[str, ...] = ()
    extra_in_db: tuple[str, ...] = ()
    column_mismatches: tuple[str, ...] = ()
    fk_mismatches: tuple[str, ...] = ()
    index_mismatches: tuple[str, ...] = ()


@dataclass(frozen=True)
class SchemaInspectionSnapshot:
    """Complete read-only inspection snapshot with deterministic schema fingerprint."""

    source_mode: str  # "sqlalchemy_metadata" | "sqlalchemy_plus_postgres"
    schema_name: str
    tables: dict[str, TableInspection] = field(default_factory=dict)
    live_db_inspected: bool = False
    live_db_error: str | None = None
    drift_report: SchemaDriftReport | None = None
    fingerprint: str = ""

    def to_dict(self) -> dict[str, Any]:
        """Serialize snapshot cleanly to a JSON-compatible dictionary."""
        return asdict(self)


def _format_default(col: Any) -> str | None:
    if col.server_default is not None:
        arg = getattr(col.server_default, "arg", col.server_default)
        text_val = getattr(arg, "text", str(arg))
        return f"server_default:{text_val}"
    if col.default is not None:
        arg = getattr(col.default, "arg", None)
        if callable(arg):
            return f"python_default:{getattr(arg, '__name__', 'callable')}"
        return f"python_default:{arg}"
    return None


def _compute_fingerprint(tables: dict[str, TableInspection]) -> str:
    canonical: dict[str, Any] = {}
    for tname in sorted(tables):
        t = tables[tname]
        canonical[tname] = {
            "schema": t.schema,
            "pk": list(t.primary_key_columns),
            "columns": [
                {
                    "name": c.name,
                    "sa_type": c.sa_type,
                    "nullable": c.nullable,
                    "pk": c.primary_key,
                    "default": c.default_value,
                    "fk": c.is_foreign_key,
                }
                for c in t.columns
            ],
            "fks": [
                {
                    "name": fk.constraint_name,
                    "cols": list(fk.constrained_columns),
                    "ref": f"{fk.referred_table}({','.join(fk.referred_columns)})",
                    "ondelete": fk.ondelete,
                }
                for fk in t.foreign_keys
            ],
            "uqs": [
                {
                    "name": uq.name,
                    "cols": list(uq.columns),
                    "nulls_not_distinct": uq.nulls_not_distinct,
                }
                for uq in t.unique_constraints
            ],
            "indexes": [
                {
                    "name": ix.name,
                    "cols": list(ix.columns),
                    "unique": ix.unique,
                    "where": ix.where_clause,
                }
                for ix in t.indexes
            ],
        }
    encoded = json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()[:16]


class SchemaInspector:
    """Read-only inspector for SQLAlchemy metadata and optional live PostgreSQL."""

    def __init__(
        self,
        metadata: MetaData | None = None,
        schema: str = "public",
    ) -> None:
        self._metadata = metadata or Base.metadata
        self._schema = schema

    def inspect_sqlalchemy_metadata(self) -> dict[str, TableInspection]:
        """Extract all table, column, and constraint facts from SQLAlchemy MetaData."""
        result: dict[str, TableInspection] = {}

        for table_name in sorted(self._metadata.tables):
            table = self._metadata.tables[table_name]
            fk_col_names = {
                el.parent.name
                for fk in table.foreign_key_constraints
                for el in fk.elements
            }

            columns = tuple(
                ColumnInspection(
                    name=col.name,
                    sa_type=str(col.type),
                    pg_type=None,
                    nullable=bool(col.nullable),
                    primary_key=bool(col.primary_key),
                    default_value=_format_default(col),
                    is_tenant_key=(col.name == "tenant_id"),
                    is_foreign_key=(col.name in fk_col_names),
                )
                for col in table.columns
            )

            pk_cols = tuple(c.name for c in table.primary_key.columns)

            fks = tuple(
                ForeignKeyInspection(
                    constraint_name=fk.name or "",
                    constrained_columns=tuple(el.parent.name for el in fk.elements),
                    referred_schema=fk.referred_table.schema or self._schema,
                    referred_table=fk.referred_table.name,
                    referred_columns=tuple(el.column.name for el in fk.elements),
                    ondelete=fk.ondelete,
                    is_tenant_scoped=(
                        "tenant_id" in {el.parent.name for el in fk.elements}
                        or fk.referred_table.name == "tenants"
                    ),
                )
                for fk in sorted(
                    table.foreign_key_constraints, key=lambda c: c.name or ""
                )
            )

            uqs = tuple(
                UniqueConstraintInspection(
                    name=c.name or "",
                    columns=tuple(col.name for col in c.columns),
                    nulls_not_distinct=bool(
                        c.dialect_kwargs.get("postgresql_nulls_not_distinct", False)
                    ),
                )
                for c in sorted(
                    (
                        con
                        for con in table.constraints
                        if isinstance(con, UniqueConstraint)
                    ),
                    key=lambda con: con.name or "",
                )
            )

            idxs = tuple(
                IndexInspection(
                    name=ix.name or "",
                    columns=tuple(col.name for col in ix.columns),
                    unique=bool(ix.unique),
                    where_clause=(
                        str(ix.dialect_options["postgresql"].get("where"))
                        if ix.dialect_options.get("postgresql", {}).get("where")
                        is not None
                        else None
                    ),
                )
                for ix in sorted(table.indexes, key=lambda i: i.name or "")
            )

            checks = tuple(
                sorted(
                    con.name or str(con.sqltext)
                    for con in table.constraints
                    if isinstance(con, CheckConstraint)
                )
            )

            tenant_fk_targets = tuple(
                sorted(
                    {
                        fk.referred_table
                        for fk in fks
                        if fk.is_tenant_scoped
                    }
                )
            )

            result[table_name] = TableInspection(
                name=table_name,
                schema=table.schema or self._schema,
                columns=columns,
                primary_key_columns=pk_cols,
                foreign_keys=fks,
                unique_constraints=uqs,
                indexes=idxs,
                check_constraints=checks,
                has_tenant_id=("tenant_id" in {c.name for c in columns}),
                tenant_fk_targets=tenant_fk_targets,
            )

        return result

    def inspect_live_postgres(
        self,
        engine: Engine,
        *,
        exclude_tables: tuple[str, ...] = ("alembic_version",),
    ) -> dict[str, TableInspection]:
        """Inspect live PostgreSQL tables in strictly read-only mode."""
        with engine.connect() as conn:
            insp = sa_inspect(conn)
            return self._inspect_with_sa_inspector(insp, exclude_tables=exclude_tables)

    def _inspect_with_sa_inspector(
        self,
        insp: Any,
        *,
        exclude_tables: tuple[str, ...] = ("alembic_version",),
    ) -> dict[str, TableInspection]:
        """Extract table metadata from an active SQLAlchemy Inspector."""
        db_table_names = sorted(
            t for t in insp.get_table_names(schema=self._schema) if t not in exclude_tables
        )
        result: dict[str, TableInspection] = {}

        for table_name in db_table_names:
            pk_info = insp.get_pk_constraint(table_name, schema=self._schema)
            pk_cols = tuple(pk_info.get("constrained_columns") or ())
            raw_fks = insp.get_foreign_keys(table_name, schema=self._schema)
            fk_col_names = {
                col for fk in raw_fks for col in (fk.get("constrained_columns") or ())
            }

            raw_cols = insp.get_columns(table_name, schema=self._schema)
            columns = tuple(
                ColumnInspection(
                    name=col["name"],
                    sa_type=str(col["type"]),
                    pg_type=str(col["type"]),
                    nullable=bool(col["nullable"]),
                    primary_key=(col["name"] in pk_cols),
                    default_value=(
                        f"server_default:{col['default']}"
                        if col.get("default") is not None
                        else None
                    ),
                    is_tenant_key=(col["name"] == "tenant_id"),
                    is_foreign_key=(col["name"] in fk_col_names),
                )
                for col in raw_cols
            )

            fks = tuple(
                ForeignKeyInspection(
                    constraint_name=fk.get("name") or "",
                    constrained_columns=tuple(fk.get("constrained_columns") or ()),
                    referred_schema=fk.get("referred_schema") or self._schema,
                    referred_table=fk["referred_table"],
                    referred_columns=tuple(fk.get("referred_columns") or ()),
                    ondelete=(fk.get("options") or {}).get("ondelete"),
                    is_tenant_scoped=(
                        "tenant_id" in (fk.get("constrained_columns") or ())
                        or fk["referred_table"] == "tenants"
                    ),
                )
                for fk in sorted(raw_fks, key=lambda item: item.get("name") or "")
            )

            uqs = tuple(
                UniqueConstraintInspection(
                    name=uq.get("name") or "",
                    columns=tuple(uq.get("column_names") or ()),
                    nulls_not_distinct=bool(
                        (uq.get("dialect_options") or {}).get(
                            "postgresql_nulls_not_distinct", False
                        )
                    ),
                )
                for uq in sorted(
                    insp.get_unique_constraints(table_name, schema=self._schema),
                    key=lambda item: item.get("name") or "",
                )
            )

            idxs = tuple(
                IndexInspection(
                    name=ix.get("name") or "",
                    columns=tuple(ix.get("column_names") or ()),
                    unique=bool(ix.get("unique")),
                    where_clause=(ix.get("dialect_options") or {}).get(
                        "postgresql_where"
                    ),
                )
                for ix in sorted(
                    insp.get_indexes(table_name, schema=self._schema),
                    key=lambda item: item.get("name") or "",
                )
            )

            checks = tuple(
                sorted(
                    ck.get("name") or ck.get("sqltext") or ""
                    for ck in insp.get_check_constraints(table_name, schema=self._schema)
                )
            )

            result[table_name] = TableInspection(
                name=table_name,
                schema=self._schema,
                columns=columns,
                primary_key_columns=pk_cols,
                foreign_keys=fks,
                unique_constraints=uqs,
                indexes=idxs,
                check_constraints=checks,
                has_tenant_id=("tenant_id" in {c.name for c in columns}),
                tenant_fk_targets=tuple(
                    sorted({fk.referred_table for fk in fks if fk.is_tenant_scoped})
                ),
            )

        return result

    def compare_metadata_and_live_db(
        self,
        sa_tables: dict[str, TableInspection],
        db_tables: dict[str, TableInspection],
    ) -> SchemaDriftReport:
        """Compare SQLAlchemy model definitions against live PostgreSQL tables."""
        sa_names = set(sa_tables)
        db_names = set(db_tables)
        missing_in_db = tuple(sorted(sa_names - db_names))
        extra_in_db = tuple(sorted(db_names - sa_names))

        col_mismatches: list[str] = []
        fk_mismatches: list[str] = []
        idx_mismatches: list[str] = []

        for tname in sorted(sa_names & db_names):
            sa_t = sa_tables[tname]
            db_t = db_tables[tname]

            sa_cols = {c.name: c for c in sa_t.columns}
            db_cols = {c.name: c for c in db_t.columns}
            for cname in sorted(set(sa_cols) - set(db_cols)):
                col_mismatches.append(f"{tname}.{cname}: missing in PostgreSQL")
            for cname in sorted(set(db_cols) - set(sa_cols)):
                col_mismatches.append(f"{tname}.{cname}: unexpected in PostgreSQL")
            for cname in sorted(set(sa_cols) & set(db_cols)):
                if sa_cols[cname].nullable != db_cols[cname].nullable:
                    col_mismatches.append(
                        f"{tname}.{cname}: nullable mismatch (sa={sa_cols[cname].nullable}, db={db_cols[cname].nullable})"
                    )

            sa_fk_names = {fk.constraint_name for fk in sa_t.foreign_keys}
            db_fk_names = {fk.constraint_name for fk in db_t.foreign_keys}
            for fname in sorted(sa_fk_names ^ db_fk_names):
                fk_mismatches.append(f"{tname}.{fname}: FK drift")

            sa_ix_names = {ix.name for ix in sa_t.indexes}
            db_ix_names = {ix.name for ix in db_t.indexes}
            # Live PostgreSQL get_indexes also reports unique constraints as indexes in some versions;
            # check that every model index exists in live DB indexes.
            for iname in sorted(sa_ix_names - db_ix_names):
                idx_mismatches.append(f"{tname}.{iname}: index missing in PostgreSQL")

        in_sync = not (
            missing_in_db
            or extra_in_db
            or col_mismatches
            or fk_mismatches
            or idx_mismatches
        )
        return SchemaDriftReport(
            in_sync=in_sync,
            missing_in_db=missing_in_db,
            extra_in_db=extra_in_db,
            column_mismatches=tuple(col_mismatches),
            fk_mismatches=tuple(fk_mismatches),
            index_mismatches=tuple(idx_mismatches),
        )

    def inspect(
        self,
        *,
        include_live_db: bool = True,
        engine: Engine | None = None,
    ) -> SchemaInspectionSnapshot:
        """Build a complete SchemaInspectionSnapshot from models and optional live DB."""
        sa_tables = self.inspect_sqlalchemy_metadata()
        live_db_inspected = False
        live_db_error: str | None = None
        drift_report: SchemaDriftReport | None = None
        merged_tables = dict(sa_tables)

        if include_live_db:
            try:
                if engine is None:
                    from backend.app.database import get_engine

                    engine = get_engine()
                db_tables = self.inspect_live_postgres(engine)
                live_db_inspected = True
                drift_report = self.compare_metadata_and_live_db(sa_tables, db_tables)

                # Enrich SA columns with observed PostgreSQL physical type strings.
                for tname, sa_t in sa_tables.items():
                    db_t = db_tables.get(tname)
                    if not db_t:
                        continue
                    db_col_types = {c.name: c.pg_type for c in db_t.columns}
                    enriched_cols = tuple(
                        ColumnInspection(
                            name=c.name,
                            sa_type=c.sa_type,
                            pg_type=db_col_types.get(c.name),
                            nullable=c.nullable,
                            primary_key=c.primary_key,
                            default_value=c.default_value,
                            is_tenant_key=c.is_tenant_key,
                            is_foreign_key=c.is_foreign_key,
                        )
                        for c in sa_t.columns
                    )
                    merged_tables[tname] = TableInspection(
                        name=sa_t.name,
                        schema=sa_t.schema,
                        columns=enriched_cols,
                        primary_key_columns=sa_t.primary_key_columns,
                        foreign_keys=sa_t.foreign_keys,
                        unique_constraints=sa_t.unique_constraints,
                        indexes=sa_t.indexes,
                        check_constraints=sa_t.check_constraints,
                        has_tenant_id=sa_t.has_tenant_id,
                        tenant_fk_targets=sa_t.tenant_fk_targets,
                    )
            except Exception as exc:
                live_db_error = f"{type(exc).__name__}: {str(exc).splitlines()[0]}"
                logger.warning(
                    "Live PostgreSQL inspection unavailable; continuing with SQLAlchemy metadata only (%s)",
                    type(exc).__name__,
                )

        fingerprint = _compute_fingerprint(merged_tables)
        source_mode = (
            "sqlalchemy_plus_postgres" if live_db_inspected else "sqlalchemy_metadata"
        )
        return SchemaInspectionSnapshot(
            source_mode=source_mode,
            schema_name=self._schema,
            tables=merged_tables,
            live_db_inspected=live_db_inspected,
            live_db_error=live_db_error,
            drift_report=drift_report,
            fingerprint=fingerprint,
        )
