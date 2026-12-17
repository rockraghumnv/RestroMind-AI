"""Structured deterministic LLM context payload builder (Stage 1 only; no SQL)."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from typing import Any

from .business_glossary import BusinessGlossary
from .context_retriever import ContextRetriever, RetrievalConfig, RetrievalResult
from .relationship_mapper import RelationshipMapper
from .schema_catalog import SchemaCatalog, SchemaCatalogBuilder


@dataclass(frozen=True)
class LLMContextPayload:
    """Validated JSON-serializable database context payload for future LLM SQL generation."""

    schema_version: str
    question: str
    relevant_tables: list[dict[str, Any]]
    relevant_columns: list[dict[str, Any]]
    relationships: list[dict[str, Any]]
    business_definitions: list[dict[str, Any]]
    query_warnings: list[str]
    ambiguities: list[dict[str, Any]]
    metadata: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.schema_version:
            raise ValueError("schema_version must be non-empty")
        if not self.question.strip():
            raise ValueError("question must be non-empty")
        for tbl in self.relevant_tables:
            if not tbl.get("query_permitted", True):
                raise ValueError(
                    f"Restricted table {tbl.get('table_name')!r} must not appear in relevant_tables"
                )

    def to_dict(self) -> dict[str, Any]:
        """Return plain JSON-serializable dictionary representation."""
        return asdict(self)

    def to_json(self, *, indent: int = 2) -> str:
        """Render deterministic JSON string."""
        return json.dumps(self.to_dict(), indent=indent, sort_keys=False)


class ContextBuilder:
    """Combines catalog, relationship mapper, glossary, and retriever into LLMContextPayload."""

    def __init__(
        self,
        catalog: SchemaCatalog | None = None,
        relationship_mapper: RelationshipMapper | None = None,
        glossary: BusinessGlossary | None = None,
        retriever: ContextRetriever | None = None,
        *,
        include_live_db: bool = True,
    ) -> None:
        self._catalog = catalog or SchemaCatalogBuilder().build(
            include_live_db=include_live_db
        )
        self._mapper = relationship_mapper or RelationshipMapper(self._catalog)
        self._glossary = glossary or BusinessGlossary()
        self._retriever = retriever or ContextRetriever(
            self._catalog, self._mapper, self._glossary
        )

    @property
    def catalog(self) -> SchemaCatalog:
        return self._catalog

    @property
    def relationship_mapper(self) -> RelationshipMapper:
        return self._mapper

    @property
    def glossary(self) -> BusinessGlossary:
        return self._glossary

    def build_context(
        self,
        question: str,
        *,
        config: RetrievalConfig | None = None,
    ) -> LLMContextPayload:
        """Build a deterministic LLM context payload for a natural-language question."""
        if not question or not question.strip():
            raise ValueError("Question must be a non-empty string.")

        result: RetrievalResult = self._retriever.retrieve(question, config=config)

        relevant_tables = [
            {
                "table_name": tbl.name,
                "schema": tbl.schema,
                "domain": tbl.domain,
                "business_description": tbl.business_description,
                "grain_description": tbl.grain_description,
                "snapshot_nature": tbl.snapshot_nature,
                "tenant_scoping": tbl.tenant_scoping,
                "has_tenant_id": tbl.has_tenant_id,
                "primary_key": list(tbl.primary_key),
                "query_permitted": tbl.query_permitted,
                "relevance_score": result.table_scores.get(tbl.name, 0),
            }
            for tbl in result.selected_tables
        ]

        relevant_columns = [
            {
                "table_name": rc.table_name,
                "column_name": rc.column.name,
                "data_type": rc.column.data_type,
                "pg_type": rc.column.pg_type,
                "nullable": rc.column.nullable,
                "primary_key": rc.column.primary_key,
                "is_foreign_key": rc.column.is_foreign_key,
                "is_tenant_key": rc.column.is_tenant_key,
                "semantic_role": rc.column.semantic_role,
                "description": rc.column.description,
                "business_meaning": rc.column.business_meaning,
                "cautions": list(rc.column.cautions),
                "relevance_score": rc.score,
            }
            for rc in result.selected_columns
        ]

        relationships = [
            {
                "constraint_name": edge.constraint_name,
                "source_table": edge.source_table,
                "source_columns": list(edge.source_columns),
                "target_table": edge.target_table,
                "target_columns": list(edge.target_columns),
                "cardinality": edge.cardinality,
                "join_type_hint": edge.join_type_hint,
                "join_condition": edge.join_condition,
                "involves_tenant_identity": edge.involves_tenant_identity,
                "optional": edge.optional,
                "aggregation_risk": edge.aggregation_risk,
                "cautions": list(edge.cautions),
            }
            for edge in result.relationships
        ]

        business_definitions = [
            {
                "canonical_name": term.canonical_name,
                "definition": term.definition,
                "relevant_tables": list(term.relevant_tables),
                "relevant_columns": list(term.relevant_columns),
                "calculation_guidance": term.calculation_guidance,
                "measure_type": term.measure_type,
                "warnings": list(term.warnings),
            }
            for term in result.glossary_terms
        ]

        ambiguities = [
            {
                "code": amb.code,
                "message": amb.message,
                "involved_tables": list(amb.involved_tables),
                "clarification_options": list(amb.clarification_options),
            }
            for amb in result.ambiguities
        ]

        return LLMContextPayload(
            schema_version=self._catalog.schema_version,
            question=question.strip(),
            relevant_tables=relevant_tables,
            relevant_columns=relevant_columns,
            relationships=relationships,
            business_definitions=business_definitions,
            query_warnings=list(result.warnings),
            ambiguities=ambiguities,
            metadata={
                "source_mode": self._catalog.source_mode,
                "live_db_inspected": self._catalog.live_db_inspected,
                "truncated": result.truncated,
                "tenant_filter_required": True,
                "tenant_id_source": "authenticated_server_context_only",
                "sql_generation_enabled": False,
            },
        )
