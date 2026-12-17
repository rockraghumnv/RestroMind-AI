"""Stage 2 Dynamic SQL Generator (Call 2) and schema conformance verifier."""

from __future__ import annotations

import logging
import re
from typing import Any

from ..providers.base import LLMProvider, ProviderError, ProviderResponseError
from .exceptions import (
    InvalidModelOutputError,
    ProviderExecutionError,
    SchemaGroundingError,
)
from .models import (
    AnalyzedContext,
    QuestionAnalysis,
    SQLGenerationDraft,
    SQLGenerationResult,
)
from .prompts import build_sql_generation_messages

logger = logging.getLogger(__name__)

_SQL_JOIN_OR_CLAUSE_KEYWORDS: frozenset[str] = frozenset(
    {
        "WHERE",
        "ON",
        "USING",
        "GROUP",
        "HAVING",
        "ORDER",
        "LIMIT",
        "OFFSET",
        "LEFT",
        "RIGHT",
        "INNER",
        "OUTER",
        "FULL",
        "CROSS",
        "JOIN",
        "UNION",
        "INTERSECT",
        "EXCEPT",
        "FETCH",
        "FOR",
        "WINDOW",
        "VALUES",
        "AS",
    }
)

_DANGEROUS_SQL_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bINSERT\s+INTO\b", re.IGNORECASE),
    re.compile(r"\bUPDATE\s+[a-zA-Z_][a-zA-Z0-9_]*\s+SET\b", re.IGNORECASE),
    re.compile(r"\bDELETE\s+FROM\b", re.IGNORECASE),
    re.compile(r"\b(?:DROP|ALTER|TRUNCATE|CREATE|GRANT|REVOKE|COPY)\s+", re.IGNORECASE),
)


def _strip_sql_strings_and_comments(sql: str) -> str:
    """Replace single-quoted string literals and SQL comments with spaces for static inspection."""
    out: list[str] = []
    i = 0
    n = len(sql)
    while i < n:
        ch = sql[i]
        if ch == "'":
            out.append("''")
            i += 1
            while i < n:
                if sql[i] == "'" and i + 1 < n and sql[i + 1] == "'":
                    i += 2
                    continue
                if sql[i] == "'":
                    i += 1
                    break
                i += 1
            continue
        if ch == "-" and i + 1 < n and sql[i + 1] == "-":
            while i < n and sql[i] != "\n":
                i += 1
            out.append(" ")
            continue
        if ch == "/" and i + 1 < n and sql[i + 1] == "*":
            i += 2
            while i + 1 < n and not (sql[i] == "*" and sql[i + 1] == "/"):
                i += 1
            i += 2
            out.append(" ")
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _extract_cte_names(cleaned_sql: str) -> set[str]:
    """Extract top-level CTE identifiers from WITH ... AS (...) chains."""
    stripped = cleaned_sql.lstrip()
    if not re.match(r"^WITH\b", stripped, re.IGNORECASE):
        return set()

    cte_names: set[str] = set()
    pos = 4
    rec = re.match(r"^\s+RECURSIVE\b", stripped[pos:], re.IGNORECASE)
    if rec:
        pos += rec.end()

    n = len(stripped)
    while pos < n:
        while pos < n and stripped[pos] in " \t\r\n,":
            pos += 1
        name_match = re.match(r"([a-zA-Z_][a-zA-Z0-9_]*)", stripped[pos:])
        if not name_match:
            break
        cte_name = name_match.group(1)
        if cte_name.upper() in {"SELECT", "INSERT", "UPDATE", "DELETE"}:
            break
        pos += name_match.end()

        # Optional CTE column list before AS
        opt_cols = re.match(r"\s*\([^)]*\)", stripped[pos:])
        if opt_cols:
            pos += opt_cols.end()

        as_match = re.match(r"\s+AS\s*\(", stripped[pos:], re.IGNORECASE)
        if not as_match:
            break
        cte_names.add(cte_name.lower())
        pos += as_match.end()

        # Balance parentheses across the CTE body
        depth = 1
        while pos < n and depth > 0:
            if stripped[pos] == "(":
                depth += 1
            elif stripped[pos] == ")":
                depth -= 1
            pos += 1

        while pos < n and stripped[pos].isspace():
            pos += 1
        if pos < n and stripped[pos] == ",":
            pos += 1
            continue
        break

    return cte_names


def _extract_table_refs_and_aliases(
    cleaned_sql: str,
) -> tuple[list[tuple[str | None, str]], dict[str, str]]:
    """Extract referenced FROM/JOIN (schema, table) pairs and alias->table mappings."""
    # Mask EXTRACT(... FROM ...) / TRIM(... FROM ...) so inner FROM isn't parsed as a table.
    masked = re.sub(
        r"\b(?:EXTRACT|TRIM)\s*\([^()]*\)",
        "FN_CALL()",
        cleaned_sql,
        flags=re.IGNORECASE,
    )
    pattern = re.compile(
        r"(?<!DISTINCT\s)\b(?:FROM|JOIN)\s+(?:(?P<schema>[a-zA-Z_][a-zA-Z0-9_]*)\.)?(?P<table>[a-zA-Z_][a-zA-Z0-9_]*)(?:\s+(?:AS\s+)?(?P<alias>[a-zA-Z_][a-zA-Z0-9_]*))?",
        re.IGNORECASE,
    )
    refs: list[tuple[str | None, str]] = []
    aliases: dict[str, str] = {}
    for match in pattern.finditer(masked):
        schema = match.group("schema")
        table = match.group("table").lower()
        alias = match.group("alias")
        refs.append((schema.lower() if schema else None, table))
        aliases[table] = table
        if alias and alias.upper() not in _SQL_JOIN_OR_CLAUSE_KEYWORDS:
            aliases[alias.lower()] = table
    return refs, aliases


def _extract_bind_parameters(cleaned_sql: str) -> set[str]:
    """Extract named bind parameters (:name) while ignoring PostgreSQL ::type casts."""
    without_casts = re.sub(r"::[a-zA-Z_][a-zA-Z0-9_]*", " ", cleaned_sql)
    return set(re.findall(r"(?<!:):([a-zA-Z_][a-zA-Z0-9_]*)", without_casts))


def _verify_draft_conformance(
    draft: SQLGenerationDraft,
    analyzed_context: AnalyzedContext,
) -> str:
    """Verify Stage 2 structural conformance of SQL, schema references, and bind parameters."""
    raw_sql = draft.sql_query.strip()
    if raw_sql.endswith(";"):
        raw_sql = raw_sql[:-1].strip()
    if not raw_sql:
        raise InvalidModelOutputError("Model returned an empty sql_query.")

    cleaned = _strip_sql_strings_and_comments(raw_sql)
    if ";" in cleaned:
        raise InvalidModelOutputError(
            "Model returned multiple SQL statements; only a single SELECT/CTE statement is permitted."
        )
    if not re.match(r"^(?:SELECT|WITH)\b", cleaned.lstrip(), re.IGNORECASE):
        raise InvalidModelOutputError(
            "Generated SQL must start with SELECT or WITH."
        )
    for danger_pat in _DANGEROUS_SQL_PATTERNS:
        if danger_pat.search(cleaned):
            raise InvalidModelOutputError(
                f"Generated SQL contains prohibited non-read-only clause matching {danger_pat.pattern!r}."
            )

    allowed_tables = set(analyzed_context.relevant_tables)
    allowed_cols_map = analyzed_context.allowed_columns_by_table()

    # 1. Verify declared used_tables / used_columns metadata.
    for declared_tbl in draft.used_tables:
        if declared_tbl not in allowed_tables:
            raise SchemaGroundingError(
                f"Model declared disallowed table {declared_tbl!r} outside AnalyzedContext."
            )
    for tbl, cols in draft.used_columns.items():
        if tbl not in allowed_tables:
            raise SchemaGroundingError(
                f"Model declared columns for disallowed table {tbl!r}."
            )
        unknown = set(cols) - allowed_cols_map.get(tbl, set())
        if unknown:
            raise SchemaGroundingError(
                f"Model declared unknown/unselected columns for {tbl!r}: {sorted(unknown)}"
            )

    # 2. Verify physical tables and qualified columns parsed directly from SQL text.
    cte_names = _extract_cte_names(cleaned)
    table_refs, aliases = _extract_table_refs_and_aliases(cleaned)

    physical_tables_used: set[str] = set()
    for schema_name, tbl_name in table_refs:
        if schema_name and schema_name != "public":
            raise SchemaGroundingError(
                f"Generated SQL references unauthorized schema '{schema_name}.{tbl_name}'."
            )
        if tbl_name in cte_names:
            continue
        if tbl_name not in allowed_tables:
            raise SchemaGroundingError(
                f"Generated SQL references table {tbl_name!r} not permitted by AnalyzedContext ({sorted(allowed_tables)})."
            )
        physical_tables_used.add(tbl_name)

    if not physical_tables_used:
        raise InvalidModelOutputError(
            "Generated SQL does not reference any permitted physical table."
        )

    # Validate qualified column references like alias.column_name or table.column_name
    without_casts = re.sub(r"::[a-zA-Z_][a-zA-Z0-9_]*", " ", cleaned)
    for qual, col_name in re.findall(
        r"(?<![0-9.])\b([a-zA-Z_][a-zA-Z0-9_]*)\.([a-zA-Z_][a-zA-Z0-9_]*)\b",
        without_casts,
    ):
        q_low = qual.lower()
        c_low = col_name.lower()
        if q_low == "public" and c_low in allowed_tables:
            continue
        resolved_tbl = aliases.get(q_low, q_low)
        if resolved_tbl in cte_names:
            continue
        if resolved_tbl in allowed_tables:
            if c_low not in allowed_cols_map.get(resolved_tbl, set()):
                raise SchemaGroundingError(
                    f"Generated SQL references unpermitted or unknown column '{resolved_tbl}.{c_low}'."
                )

    # 3. Verify named bind parameters cleanly separate user values from SQL & protect tenant_id.
    sql_params = _extract_bind_parameters(cleaned)
    if "tenant_id" in draft.parameters:
        raise InvalidModelOutputError(
            "Model must not set or guess 'tenant_id' inside parameters; it must stay server-bound."
        )

    tenant_scoped_used = any(
        d.get("has_tenant_id")
        for d in analyzed_context.table_details
        if d.get("table_name") in physical_tables_used
    )
    if tenant_scoped_used and "tenant_id" not in sql_params:
        raise InvalidModelOutputError(
            "Generated SQL queries tenant-owned tables without required ':tenant_id' bind parameter."
        )

    expected_user_params = set(draft.parameters.keys())
    non_server_sql_params = sql_params - {"tenant_id"}
    missing_values = non_server_sql_params - expected_user_params
    unused_values = expected_user_params - non_server_sql_params
    if missing_values or unused_values:
        raise InvalidModelOutputError(
            f"SQL bind parameter mismatch: missing_values={sorted(missing_values)}, unused_values={sorted(unused_values)}."
        )

    return raw_sql


class SQLGenerator:
    """Generates and schema-verifies dynamic PostgreSQL SQL using an LLMProvider."""

    def __init__(self, provider: LLMProvider) -> None:
        self._provider = provider

    def generate(
        self,
        question_analysis: QuestionAnalysis,
        analyzed_context: AnalyzedContext,
    ) -> SQLGenerationResult:
        """Run the ambiguity gate and Call 2 dynamic SQL generation."""
        # Ambiguity gate: return clarification_required without generating executable SQL.
        if analyzed_context.blocking_ambiguities or not analyzed_context.relevant_tables:
            blocking_msgs = [a.message for a in analyzed_context.blocking_ambiguities]
            options: list[str] = []
            for amb in analyzed_context.blocking_ambiguities:
                options.extend(amb.clarification_options)

            return SQLGenerationResult(
                status="clarification_required",
                original_question=analyzed_context.question,
                interpreted_intent=question_analysis.summary,
                relevant_tables=list(analyzed_context.relevant_tables),
                relevant_columns=list(analyzed_context.relevant_columns),
                sql_query=None,
                parameters={},
                explanation=(
                    "Clarification is required before generating SQL: "
                    + ("; ".join(blocking_msgs) if blocking_msgs else "no matching domain tables.")
                ),
                assumptions=list(analyzed_context.non_blocking_assumptions),
                warnings=list(analyzed_context.warnings),
                ambiguities=list(analyzed_context.ambiguities),
                schema_version=analyzed_context.schema_version,
                metadata={
                    "aggregation_grain": analyzed_context.aggregation_grain,
                    "clarification_options": options,
                    "provider": self._provider.provider_name,
                    "sql_generation_called": False,
                },
            )

        messages = build_sql_generation_messages(
            analyzed_context.question,
            question_analysis,
            analyzed_context,
        )

        try:
            draft, llm_resp = self._provider.generate_structured(
                messages,
                SQLGenerationDraft,
            )
        except ProviderResponseError as exc:
            raise InvalidModelOutputError(
                f"Invalid structured SQL draft from provider: {exc}"
            ) from exc
        except ProviderError as exc:
            raise ProviderExecutionError(
                f"SQL generation provider failure ({exc.provider_name}): {exc}"
            ) from exc

        verified_sql = _verify_draft_conformance(draft, analyzed_context)

        combined_assumptions = list(analyzed_context.non_blocking_assumptions)
        for item in draft.assumptions:
            if item not in combined_assumptions:
                combined_assumptions.append(item)

        logger.info(
            "Generated Stage 2 SQL schema_version=%s provider=%s tables=%s params=%s",
            analyzed_context.schema_version,
            llm_resp.provider_name,
            analyzed_context.relevant_tables,
            sorted(draft.parameters.keys()),
        )

        return SQLGenerationResult(
            status="success",
            original_question=analyzed_context.question,
            interpreted_intent=draft.interpreted_intent,
            relevant_tables=list(analyzed_context.relevant_tables),
            relevant_columns=list(analyzed_context.relevant_columns),
            sql_query=verified_sql,
            parameters=dict(draft.parameters),
            explanation=draft.explanation,
            assumptions=combined_assumptions,
            warnings=list(analyzed_context.warnings),
            ambiguities=list(analyzed_context.ambiguities),
            schema_version=analyzed_context.schema_version,
            metadata={
                "aggregation_grain": analyzed_context.aggregation_grain,
                "used_tables": list(draft.used_tables),
                "provider": llm_resp.provider_name,
                "model": llm_resp.model_name,
                "context_llm_usage": (
                    analyzed_context.llm_usage.model_dump()
                    if analyzed_context.llm_usage
                    else None
                ),
                "sql_llm_usage": llm_resp.usage.model_dump(),
                "required_server_parameters": ["tenant_id"],
                "sql_generation_called": True,
                "execution_enabled": False,
            },
        )
