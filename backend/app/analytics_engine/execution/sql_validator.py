"""SQLGlot PostgreSQL AST validator for Stage 2-3 security and schema enforcement."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import sqlglot
from sqlglot import errors as sqlglot_errors
from sqlglot import exp
from sqlglot.dialects.postgres import Postgres

from ..context.schema_catalog import SchemaCatalog
from ..generation.models import AnalyzedContext
from .exceptions import SQLValidationError
from .models import ExecutionConfig, SQLValidationReport


class _ColonBindPostgres(Postgres):
    """PostgreSQL generator preserving SQLAlchemy named bind placeholders (:param)."""

    class Generator(Postgres.Generator):
        def placeholder_sql(self, expression: exp.Placeholder) -> str:
            if expression.name:
                return f":{expression.name}"
            return super().placeholder_sql(expression)


_DIALECT_INSTANCE = _ColonBindPostgres()

_PROHIBITED_AST_TYPES: tuple[type[exp.Expression], ...] = tuple(
    cls
    for cls in (
        getattr(exp, "Insert", None),
        getattr(exp, "Update", None),
        getattr(exp, "Delete", None),
        getattr(exp, "Drop", None),
        getattr(exp, "Alter", None),
        getattr(exp, "Create", None),
        getattr(exp, "Command", None),
        getattr(exp, "Copy", None),
        getattr(exp, "Merge", None),
        getattr(exp, "TruncateTable", None),
        getattr(exp, "Transaction", None),
        getattr(exp, "Commit", None),
        getattr(exp, "Rollback", None),
        getattr(exp, "Set", None),
        getattr(exp, "Use", None),
        getattr(exp, "Into", None),
        getattr(exp, "Lock", None),
        getattr(exp, "Grant", None),
        getattr(exp, "Revoke", None),
        getattr(exp, "Analyze", None),
        getattr(exp, "CurrentUser", None),
        getattr(exp, "SessionUser", None),
        getattr(exp, "LoadData", None),
    )
    if cls is not None
)

_SAFE_TYPED_FUNCTIONS: frozenset[str] = frozenset(
    {
        "ABS",
        "ALL",
        "AND",
        "ANONYMOUS",
        "ANY",
        "APPROX_DISTINCT",
        "ARRAY",
        "AVG",
        "BETWEEN",
        "CASE",
        "CAST",
        "CEIL",
        "COALESCE",
        "CONCAT",
        "COUNT",
        "CURRENT_DATE",
        "DATE",
        "DATE_ADD",
        "DATE_DIFF",
        "DATE_PART",
        "DATE_SUB",
        "DATE_TRUNC",
        "DENSE_RANK",
        "DISTINCT",
        "EXTRACT",
        "FILTER",
        "FLOOR",
        "GREATEST",
        "IF",
        "ILIKE",
        "IN",
        "INTERVAL",
        "IS",
        "LEAST",
        "LENGTH",
        "LIKE",
        "LOWER",
        "LTRIM",
        "MAX",
        "MIN",
        "MOD",
        "NOT",
        "NULLIF",
        "OR",
        "ORDER",
        "OVER",
        "POWER",
        "RANK",
        "ROUND",
        "ROW_NUMBER",
        "RTRIM",
        "STDDEV",
        "STDDEV_SAMP",
        "SUBSTRING",
        "SUM",
        "TIME_TO_STR",
        "TIMESTAMP_TRUNC",
        "TO_CHAR",
        "TO_DATE",
        "TRIM",
        "TRUNC",
        "TRY_CAST",
        "UPPER",
        "VARIANCE",
        "WINDOW",
    }
)

_SAFE_ANONYMOUS_FUNCTIONS: frozenset[str] = frozenset(
    {
        "array_agg",
        "bool_and",
        "bool_or",
        "btrim",
        "date_bin",
        "split_part",
        "string_agg",
        "to_number",
    }
)


def _iter_current_select_nodes(select_node: exp.Select) -> Iterator[exp.Expression]:
    """Yield AST descendants inside `select_node` without entering nested SELECTs/CTEs."""

    def _prune(node: exp.Expression) -> bool:
        return node is not select_node and isinstance(node, (exp.Select, exp.CTE))

    yield select_node
    for child in select_node.iter_expressions():
        if _prune(child):
            continue
        yield from child.walk(prune=_prune)


def _and_conjuncts(node: exp.Expression | None) -> list[exp.Expression]:
    """Split top-level `AND` chains cleanly without descending into `OR` branches."""
    if node is None:
        return []
    if isinstance(node, exp.Paren):
        return _and_conjuncts(node.this)
    if isinstance(node, exp.And):
        return _and_conjuncts(node.this) + _and_conjuncts(node.expression)
    return [node]


def _extract_placeholder_name(expr: exp.Expression) -> str | None:
    if isinstance(expr, exp.Paren):
        return _extract_placeholder_name(expr.this)
    if isinstance(expr, exp.Cast):
        return _extract_placeholder_name(expr.this)
    if isinstance(expr, exp.Placeholder) and expr.name:
        return expr.name
    return None


def _extract_column_ref(expr: exp.Expression) -> tuple[str | None, str] | None:
    if isinstance(expr, exp.Paren):
        return _extract_column_ref(expr.this)
    if isinstance(expr, exp.Column):
        tbl = expr.table.lower() if expr.table else None
        return tbl, expr.name.lower()
    return None


def _extract_tenant_placeholder_alias(
    conj: exp.Expression,
    single_source_alias: str | None = None,
) -> str | None:
    """Return the aliased table bound to `:tenant_id` by an equality conjunct, if any."""
    if not isinstance(conj, exp.EQ):
        return None
    lref = _extract_column_ref(conj.this)
    rref = _extract_column_ref(conj.expression)
    lph = _extract_placeholder_name(conj.this)
    rph = _extract_placeholder_name(conj.expression)
    if lref and lref[1] == "tenant_id" and rph == "tenant_id":
        return lref[0] or single_source_alias
    if rref and rref[1] == "tenant_id" and lph == "tenant_id":
        return rref[0] or single_source_alias
    return None


def _check_tenant_id_abuse(tree: exp.Expression) -> None:
    """Reject any expression comparing `tenant_id` to literals, non-tenant placeholders, or NULL checks."""
    for node in tree.walk():
        if isinstance(node, (exp.EQ, exp.NEQ, exp.GT, exp.GTE, exp.LT, exp.LTE, exp.Like, exp.ILike, exp.Is, exp.In)):
            left = getattr(node, "this", None)
            right = getattr(node, "expression", None)
            left_col = _extract_column_ref(left) if left is not None else None
            right_col = _extract_column_ref(right) if right is not None else None
            left_is_tid = bool(left_col and left_col[1] == "tenant_id")
            right_is_tid = bool(right_col and right_col[1] == "tenant_id")

            if not (left_is_tid or right_is_tid):
                continue
            if not isinstance(node, exp.EQ):
                raise SQLValidationError(
                    "Only equality predicates on tenant_id are permitted (no !=, IS NOT NULL, IN, LIKE, or range overrides)."
                )
            other = right if left_is_tid else left
            other_col = right_col if left_is_tid else left_col
            if other_col is not None:
                if other_col[1] != "tenant_id":
                    raise SQLValidationError(
                        "tenant_id equijoins must join strictly against another tenant_id column."
                    )
                continue
            ph = _extract_placeholder_name(other) if other is not None else None
            if ph != "tenant_id":
                raise SQLValidationError(
                    "tenant_id comparisons must use the trusted ':tenant_id' parameter, never hardcoded literals or other parameters."
                )


def _extract_cte_info(cte: exp.CTE) -> tuple[set[str], bool]:
    """Return `(projected_columns, projects_unmodified_tenant_id)` for a CTE."""
    outputs: set[str] = set()
    alias_expr = cte.args.get("alias")
    if isinstance(alias_expr, exp.TableAlias):
        for col_id in alias_expr.columns:
            outputs.add(col_id.name.lower())

    direct_tenant_proj = False
    sub = cte.this
    if isinstance(sub, exp.Select):
        for proj in sub.expressions:
            alias = proj.alias_or_name
            if alias and alias != "*":
                outputs.add(alias.lower())
            if (alias or "").lower() == "tenant_id":
                inner = proj.this if isinstance(proj, exp.Alias) else proj
                if isinstance(inner, exp.Column) and inner.name.lower() == "tenant_id":
                    direct_tenant_proj = True
    return outputs, direct_tenant_proj


def _get_source_tables_in_select(
    select_node: exp.Select,
) -> list[tuple[exp.Table, str | None]]:
    """Return `(table_expr, join_kind)` for immediate FROM and JOIN tables in `select_node`."""
    sources: list[tuple[exp.Table, str | None]] = []
    from_clause = select_node.args.get("from_")
    if isinstance(from_clause, exp.From):
        this_expr = from_clause.this
        if isinstance(this_expr, exp.Table):
            sources.append((this_expr, None))

    for join in select_node.args.get("joins") or []:
        if isinstance(join, exp.Join) and isinstance(join.this, exp.Table):
            kind = (join.kind or "").upper() or (join.side or "").upper() or "INNER"
            sources.append((join.this, kind))
    return sources


class SQLAstValidator:
    """Validates generated PostgreSQL SQL using SQLGlot AST inspection."""

    def __init__(self, catalog: SchemaCatalog) -> None:
        self._catalog = catalog

    def validate(
        self,
        sql_query: str,
        *,
        parameters: dict[str, Any] | None = None,
        analyzed_context: AnalyzedContext | None = None,
        config: ExecutionConfig | None = None,
    ) -> SQLValidationReport:
        """Parse, security-validate, schema-verify, and bound-check a PostgreSQL query."""
        cfg = config or ExecutionConfig()
        user_params = dict(parameters or {})

        raw = (sql_query or "").strip()
        if not raw:
            raise SQLValidationError("Generated SQL query is empty.")
        if "tenant_id" in user_params:
            raise SQLValidationError(
                "Caller parameters must not contain 'tenant_id'; tenant_id is injected server-side."
            )

        try:
            trees = sqlglot.parse(raw, read="postgres")
        except sqlglot_errors.ParseError as exc:
            raise SQLValidationError(f"SQL syntax parse error under PostgreSQL dialect: {exc}") from exc

        non_empty = [t for t in trees if t is not None]
        if len(non_empty) != 1:
            raise SQLValidationError(
                f"Expected exactly 1 SQL statement, found {len(non_empty)}."
            )
        tree = non_empty[0]

        if not isinstance(tree, exp.Select):
            raise SQLValidationError(
                f"Only single SELECT / WITH ... SELECT statements are allowed; got {type(tree).__name__}."
            )

        # 1. Walk entire AST to block prohibited nodes, INTO, LOCK, and unsafe functions.
        for node in tree.walk():
            if _PROHIBITED_AST_TYPES and isinstance(node, _PROHIBITED_AST_TYPES):
                raise SQLValidationError(
                    f"Prohibited SQL construct detected: {type(node).__name__}."
                )
            if isinstance(node, exp.Select):
                if node.args.get("into") is not None:
                    raise SQLValidationError("SELECT INTO is prohibited.")
                if node.args.get("locks"):
                    raise SQLValidationError("Row locking clauses (FOR UPDATE/SHARE) are prohibited.")
            if isinstance(node, exp.Func):
                if isinstance(node, exp.Anonymous):
                    fn_name = node.name.lower()
                    if fn_name not in _SAFE_ANONYMOUS_FUNCTIONS:
                        raise SQLValidationError(
                            f"Disallowed PostgreSQL function call: '{node.name}()'."
                        )
                else:
                    fn_upper = (node.sql_name() or "").upper()
                    if fn_upper not in _SAFE_TYPED_FUNCTIONS:
                        raise SQLValidationError(
                            f"Disallowed SQL function/operator: '{fn_upper}'."
                        )

        _check_tenant_id_abuse(tree)

        # 2. Collect CTEs cleanly and block attempts to shadow restricted table names.
        cte_outputs: dict[str, set[str]] = {}
        cte_verified_tenant: dict[str, bool] = {}
        for cte in tree.find_all(exp.CTE):
            cname = cte.alias_or_name.lower()
            cat_tbl = self._catalog.get_table(cname)
            if cat_tbl is not None and not cat_tbl.query_permitted:
                raise SQLValidationError(
                    f"CTE name {cname!r} collides with restricted table name."
                )
            outputs, has_direct_tenant = _extract_cte_info(cte)
            cte_outputs[cname] = outputs
            cte_verified_tenant[cname] = has_direct_tenant
        cte_names = set(cte_outputs.keys())

        allowed_ctx_tables = (
            set(analyzed_context.relevant_tables) if analyzed_context is not None else None
        )
        allowed_ctx_cols = (
            analyzed_context.allowed_columns_by_table()
            if analyzed_context is not None
            else None
        )

        # Validate bottom-up (inner CTEs / subqueries before outer SELECTs).
        referenced_tables_set: set[str] = set()
        referenced_columns_map: dict[str, set[str]] = {}
        has_tenant_tables = False

        all_selects = list(reversed(list(tree.find_all(exp.Select))))
        for sel in all_selects:
            is_tenant_scoped = self._validate_select_scope(
                sel=sel,
                cte_names=cte_names,
                cte_outputs=cte_outputs,
                cte_verified_tenant=cte_verified_tenant,
                allowed_ctx_tables=allowed_ctx_tables,
                allowed_ctx_cols=allowed_ctx_cols,
                referenced_tables_set=referenced_tables_set,
                referenced_columns_map=referenced_columns_map,
            )
            if is_tenant_scoped:
                has_tenant_tables = True

        # Reject stray unvalidated Table nodes (e.g. if any remained outside standard FROM/JOIN).
        for tbl_node in tree.find_all(exp.Table):
            if tbl_node.db and tbl_node.db.lower() != "public":
                raise SQLValidationError(
                    f"Disallowed schema '{tbl_node.db}.{tbl_node.name}'; only 'public' is permitted."
                )
            tname = tbl_node.name.lower()
            if tname not in cte_names and tname not in referenced_tables_set:
                self._check_table_permitted(tname, allowed_ctx_tables)

        if not referenced_tables_set:
            raise SQLValidationError(
                "SQL query must reference at least one approved physical table."
            )

        # 3. Validate placeholders and bind parameters.
        placeholder_names: set[str] = set()
        for ph in tree.find_all(exp.Placeholder):
            if not ph.name:
                raise SQLValidationError(
                    "Positional placeholders ('?' or '$1') are prohibited; use named ':param' binds."
                )
            placeholder_names.add(ph.name)

        if has_tenant_tables and "tenant_id" not in placeholder_names:
            raise SQLValidationError(
                "Missing required ':tenant_id' placeholder on tenant-owned query."
            )

        non_tenant_placeholders = placeholder_names - {"tenant_id"}
        missing_in_params = non_tenant_placeholders - set(user_params.keys())
        extra_in_params = set(user_params.keys()) - non_tenant_placeholders
        if missing_in_params or extra_in_params:
            raise SQLValidationError(
                f"Parameter mismatch between SQL and caller arguments: missing={sorted(missing_in_params)}, extra={sorted(extra_in_params)}."
            )

        # 4. Enforce result row cap <= config.max_rows (500).
        limit_injected = False
        limit_expr = tree.args.get("limit")
        if limit_expr is None:
            tree.set("limit", exp.Limit(expression=exp.Literal.number(cfg.max_rows)))
            limit_applied = cfg.max_rows
            limit_injected = True
        else:
            limit_inner = limit_expr.expression
            if isinstance(limit_inner, exp.Literal) and not limit_inner.is_string:
                if "." in str(limit_inner.name):
                    raise SQLValidationError("LIMIT must be a positive integer, not a decimal.")
                try:
                    req_limit = int(limit_inner.name)
                except (ValueError, OverflowError) as exc:
                    raise SQLValidationError("Invalid LIMIT integer literal.") from exc
                if req_limit <= 0:
                    raise SQLValidationError("LIMIT must be positive.")
                if req_limit > cfg.max_rows:
                    tree.set("limit", exp.Limit(expression=exp.Literal.number(cfg.max_rows)))
                    limit_applied = cfg.max_rows
                else:
                    limit_applied = req_limit
            else:
                ph_name = _extract_placeholder_name(limit_inner)
                if not ph_name or ph_name not in user_params:
                    raise SQLValidationError(
                        "Unsupported non-literal LIMIT expression; provide a positive integer literal or bound integer parameter."
                    )
                raw_limit_param = user_params[ph_name]
                if isinstance(raw_limit_param, bool) or not isinstance(raw_limit_param, int):
                    raise SQLValidationError("Parameterized LIMIT must be an integer.")
                if raw_limit_param <= 0 or raw_limit_param > cfg.max_rows:
                    raise SQLValidationError(
                        f"Parameterized LIMIT {raw_limit_param} exceeds allowed maximum {cfg.max_rows}."
                    )
                limit_applied = raw_limit_param

        normalized_sql = _DIALECT_INSTANCE.generate(tree)

        return SQLValidationReport(
            valid=True,
            normalized_sql=normalized_sql,
            statement_type="SELECT",
            cte_names=sorted(cte_names),
            referenced_tables=sorted(referenced_tables_set),
            referenced_columns={
                k: sorted(v) for k, v in sorted(referenced_columns_map.items())
            },
            parameter_names=sorted(placeholder_names),
            limit_applied=limit_applied,
            limit_injected=limit_injected,
            tenant_scoping_verified=has_tenant_tables or not referenced_tables_set,
        )

    def _check_table_permitted(
        self,
        table_name: str,
        allowed_ctx_tables: set[str] | None,
    ) -> Any:
        cat_tbl = self._catalog.get_table(table_name)
        if cat_tbl is None:
            raise SQLValidationError(f"Unknown table referenced: {table_name!r}.")
        if not cat_tbl.query_permitted:
            raise SQLValidationError(
                f"Table {table_name!r} is restricted (query_permitted=False)."
            )
        if allowed_ctx_tables is not None and table_name not in allowed_ctx_tables:
            raise SQLValidationError(
                f"Table {table_name!r} is not in AnalyzedContext ({sorted(allowed_ctx_tables)})."
            )
        return cat_tbl

    def _allowed_columns_for_table(
        self,
        table_name: str,
        allowed_ctx_cols: dict[str, set[str]] | None,
    ) -> set[str]:
        cat_tbl = self._catalog.tables[table_name]
        all_cols = set(cat_tbl.columns.keys())
        if allowed_ctx_cols is None:
            return all_cols
        ctx_cols = allowed_ctx_cols.get(table_name, set())
        # Allow any column approved in AnalyzedContext that exists in SchemaCatalog
        return all_cols & ctx_cols

    def _validate_select_scope(
        self,
        *,
        sel: exp.Select,
        cte_names: set[str],
        cte_outputs: dict[str, set[str]],
        cte_verified_tenant: dict[str, bool],
        allowed_ctx_tables: set[str] | None,
        allowed_ctx_cols: dict[str, set[str]] | None,
        referenced_tables_set: set[str],
        referenced_columns_map: dict[str, set[str]],
    ) -> bool:
        """Validate FROM/JOIN sources, columns, and tenant predicates for one SELECT scope."""
        alias_to_source: dict[str, tuple[str, bool]] = {}  # alias -> (source_name, is_cte_or_sub)
        local_sub_outputs: dict[str, set[str]] = {}
        physical_aliases_needing_tenant: set[str] = set()
        cte_aliases_scoped: set[str] = set()

        from_sources = _get_source_tables_in_select(sel)
        for tbl_node, _join_kind in from_sources:
            if tbl_node.db and tbl_node.db.lower() != "public":
                raise SQLValidationError(
                    f"Disallowed schema '{tbl_node.db}.{tbl_node.name}'."
                )
            tname = tbl_node.name.lower()
            alias = (tbl_node.alias_or_name or tname).lower()
            if tname in cte_names:
                alias_to_source[alias] = (tname, True)
                if cte_verified_tenant.get(tname, False):
                    cte_aliases_scoped.add(alias)
            else:
                cat_tbl = self._check_table_permitted(tname, allowed_ctx_tables)
                referenced_tables_set.add(tname)
                alias_to_source[alias] = (tname, False)
                if cat_tbl.has_tenant_id:
                    physical_aliases_needing_tenant.add(alias)

        # Handle derived subquery sources strictly in local scope (no global state mutation)
        derived_nodes: list[exp.Subquery] = []
        from_clause = sel.args.get("from_")
        if isinstance(from_clause, exp.From) and isinstance(from_clause.this, exp.Subquery):
            derived_nodes.append(from_clause.this)
        for join in sel.args.get("joins") or []:
            if isinstance(join, exp.Join) and isinstance(join.this, exp.Subquery):
                derived_nodes.append(join.this)
        for sub_node in derived_nodes:
            sub_alias = (sub_node.alias_or_name or "").lower()
            if not sub_alias:
                raise SQLValidationError("Derived subqueries in FROM/JOIN must have an explicit alias.")
            sub_cols: set[str] = set()
            direct_tid = False
            if isinstance(sub_node.this, exp.Select):
                for p in sub_node.this.expressions:
                    a = p.alias_or_name
                    if a and a != "*":
                        sub_cols.add(a.lower())
                    if (a or "").lower() == "tenant_id":
                        inner = p.this if isinstance(p, exp.Alias) else p
                        if isinstance(inner, exp.Column) and inner.name.lower() == "tenant_id":
                            direct_tid = True
            key = f"__sub_{sub_alias}"
            local_sub_outputs[key] = sub_cols
            alias_to_source[sub_alias] = (key, True)
            if direct_tid:
                cte_aliases_scoped.add(sub_alias)

        # Collect projection aliases local to this SELECT (usable in ORDER BY / GROUP BY)
        select_aliases: set[str] = set()
        for proj in sel.expressions:
            # Disallow bare SELECT * or SELECT alias.* in SELECT list
            if isinstance(proj, exp.Star) or (
                isinstance(proj, exp.Column) and isinstance(proj.this, exp.Star)
            ):
                raise SQLValidationError(
                    "Wildcard '*' projections are disallowed; select explicit allowlisted columns."
                )
            if isinstance(proj, exp.Alias) and proj.alias:
                select_aliases.add(proj.alias.lower())

        # Validate every Column inside this SELECT scope (without descending into sub-SELECTs)
        for node in _iter_current_select_nodes(sel):
            if not isinstance(node, exp.Column):
                continue
            if isinstance(node.this, exp.Star):
                continue
            col_name = node.name.lower()
            qual = node.table.lower() if node.table else ""

            if qual:
                if qual not in alias_to_source:
                    # Might be a correlated reference to an outer scope CTE or outer alias;
                    # allow only if it matches an approved table/CTE in outer tree? No: fail closed
                    # unless unambiguously resolved in current scope!
                    raise SQLValidationError(
                        f"Column reference '{qual}.{col_name}' uses alias not present in current SELECT scope."
                    )
                src_name, is_cte = alias_to_source[qual]
                if is_cte:
                    known_cte_cols = local_sub_outputs.get(src_name) or cte_outputs.get(src_name, set())
                    if known_cte_cols and col_name not in known_cte_cols:
                        raise SQLValidationError(
                            f"Column '{col_name}' is not projected by CTE/subquery {src_name!r}."
                        )
                else:
                    allowed = self._allowed_columns_for_table(src_name, allowed_ctx_cols)
                    if col_name not in allowed:
                        raise SQLValidationError(
                            f"Column '{src_name}.{col_name}' is not allowed for this query."
                        )
                    referenced_columns_map.setdefault(src_name, set()).add(col_name)
            else:
                if col_name in select_aliases:
                    continue
                matched_phys: list[str] = []
                matched_cte = False
                disallowed_hit: str | None = None
                for src_name, is_cte in alias_to_source.values():
                    if is_cte:
                        known_sub = local_sub_outputs.get(src_name) or cte_outputs.get(src_name, set())
                        if col_name in known_sub:
                            matched_cte = True
                    else:
                        if col_name in self._catalog.tables[src_name].columns:
                            allowed = self._allowed_columns_for_table(
                                src_name, allowed_ctx_cols
                            )
                            if col_name in allowed:
                                matched_phys.append(src_name)
                            else:
                                disallowed_hit = f"{src_name}.{col_name}"
                if matched_phys:
                    for pt in matched_phys:
                        referenced_columns_map.setdefault(pt, set()).add(col_name)
                elif not matched_cte:
                    if disallowed_hit:
                        raise SQLValidationError(
                            f"Column '{disallowed_hit}' is not allowed for this query."
                        )
                    raise SQLValidationError(
                        f"Unqualified column '{col_name}' could not be matched to any approved source in scope."
                    )

        # Verify tenant isolation for every tenant-owned physical table in this SELECT scope.
        if not physical_aliases_needing_tenant:
            return False

        scoped_aliases: set[str] = set(cte_aliases_scoped)
        single_source_alias = (
            next(iter(alias_to_source)) if len(alias_to_source) == 1 else None
        )

        where_expr = sel.args.get("where")
        if isinstance(where_expr, exp.Where):
            for conj in _and_conjuncts(where_expr.this):
                target_alias = _extract_tenant_placeholder_alias(conj, single_source_alias)
                if target_alias:
                    scoped_aliases.add(target_alias)

        # Collect equijoins and direct `:tenant_id` filters across INNER joins only
        # (LEFT/RIGHT/FULL outer optional sides cannot satisfy tenant scoping via ON alone).
        inner_eq_pairs: list[tuple[str, str]] = []
        for join in sel.args.get("joins") or []:
            if not isinstance(join, exp.Join):
                continue
            side = (join.side or "").upper()
            kind = (join.kind or "").upper()
            is_inner = (not side and kind in ("", "INNER"))
            if not is_inner:
                continue
            on_expr = join.args.get("on")
            for conj in _and_conjuncts(on_expr):
                target_alias = _extract_tenant_placeholder_alias(conj, single_source_alias=None)
                if target_alias:
                    scoped_aliases.add(target_alias)
                    continue
                if isinstance(conj, exp.EQ):
                    lref = _extract_column_ref(conj.this)
                    rref = _extract_column_ref(conj.expression)
                    if lref and rref and lref[1] == "tenant_id" and rref[1] == "tenant_id":
                        if lref[0] and rref[0]:
                            inner_eq_pairs.append((lref[0], rref[0]))

        # Fixed-point closure over INNER JOIN tenant_id equijoins
        changed = True
        while changed:
            changed = False
            for a, b in inner_eq_pairs:
                if a in scoped_aliases and b not in scoped_aliases:
                    scoped_aliases.add(b)
                    changed = True
                elif b in scoped_aliases and a not in scoped_aliases:
                    scoped_aliases.add(a)
                    changed = True

        unscoped = physical_aliases_needing_tenant - scoped_aliases
        if unscoped:
            raise SQLValidationError(
                f"Tenant isolation failure: table alias(es) {sorted(unscoped)} lack mandatory top-level ':tenant_id' WHERE/INNER-JOIN enforcement."
            )
        return True
