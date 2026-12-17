# RestroMind AI — Dynamic SQL Analytics Engine Architecture (Stage 1)

## 1. Purpose of the Database Knowledge Foundation

RestroMind AI's Phase 2 Dynamic SQL Analytics Engine separates **database understanding** (Stage 1) from **SQL generation** (Stage 2), **secure execution** (Stage 3), **evaluation/correction** (Stage 4), and **caching** (Stage 5).

Giving an LLM raw DDL or table names alone leads to financial errors:
- Adding bank settlement deposits (`bank_statement_transactions.deposit_cr`) to POS `daily_sales.net_sales` (double-counting revenue).
- Joining multiple `1:N` fact tables directly to `outlets` without pre-aggregation (Cartesian fan-out inflating totals).
- Confusing `purchase_invoices.bill_to_label` (`Central Kitchen - Bommasandra` vs. `Staff Canteen (CK)`) when both link to the single `CK` row in `outlets`.
- Summing across `vendor_payable_snapshots` rows or equating `NULL` monetary fields with `0.00`.

Stage 1 (`backend/app/analytics_engine/context/`) solves this deterministically using SQLAlchemy introspection, optional live PostgreSQL verification, curated semantic metadata, and explicit join/glossary retrieval—without embeddings, vector databases, or LLM calls.

---

## 2. Stage 1 Module Architecture

```text
backend/app/analytics_engine/
├── __init__.py
└── context/
    ├── __init__.py
    ├── schema_inspector.py      # Read-only SQLAlchemy MetaData + live PostgreSQL inspection & drift check
    ├── schema_catalog.py        # Combines introspected schema facts with curated semantic overlays + version fingerprint
    ├── relationship_mapper.py   # Enforced FK graph, join hints, curated warnings, deterministic join-path BFS
    ├── business_glossary.py     # 20 curated restaurant finance terms + 8 global accounting rules
    ├── context_retriever.py     # Deterministic question matching, table/column pruning, and ambiguity detection
    └── context_builder.py       # Assembles deterministic JSON-serializable LLMContextPayload (no SQL generation)
```

---

## 3. End-to-End Flow (Stage 1 → Future Stages)

```mermaid
flowchart LR
    M["SQLAlchemy Base.metadata"] --> SI["SchemaInspector (Read-Only)"]
    DB[("PostgreSQL 18.7 (Optional Live Verify)")] -.-> SI
    SI --> SC["SchemaCatalogBuilder -> SchemaCatalog + schema_version"]
    SC --> RM["RelationshipMapper (FK Graph + Warnings)"]
    BG["BusinessGlossary (Terms + Financial Rules)"] --> CR["ContextRetriever"]
    SC --> CR
    RM --> CR
    Q["User Question"] --> CR
    CR --> CB["ContextBuilder -> LLMContextPayload"]
    CB -.-> S2["Stage 2: Provider-Independent LLM SQL Generator (Future)"]
    S2 -.-> S3["Stage 3: AST Validator & Read-Only Executor (Future)"]
```

1. **Schema Introspection**: `SchemaInspector` reads `Base.metadata` (always available offline) and optionally compares against live PostgreSQL via `sqlalchemy.inspect(engine)` to detect any schema drift (`SchemaDriftReport`).
2. **Catalog Assembly**: `SchemaCatalogBuilder` merges introspected structure with `TABLE_OVERLAYS`, validates 100% column coverage, and computes a deterministic `schema_version` SHA-256 fingerprint.
3. **Relationship Mapping**: `RelationshipMapper` constructs a bidirectional graph strictly from enforced PostgreSQL foreign keys, excludes `tenants` as an artificial bridge hub, attaches `fan_out` / `double_counting` / `ck_consolidation` warnings, and detects multi-path join ambiguities.
4. **Deterministic Retrieval**: `ContextRetriever` scores glossary terms, tables, and columns against the user's question, filters out low-relevance noise via absolute and relative score thresholds, expands only required master bridge tables, enforces `RetrievalConfig` size bounds, and emits explicit `AmbiguityNote`s.
5. **Context Payload Packaging**: `ContextBuilder` packages the result into a validated `LLMContextPayload` JSON object ready for future Stage 2 provider-independent LLM / LangGraph consumption.

---

## 4. Compatibility with Future Stages & Schema Evolution

- **Stage 2 (Dynamic SQL Generation / LangGraph)**: `ContextBuilder.build_context(question)` returns a provider-independent `LLMContextPayload` whose `schema_version`, `relevant_tables`, `relationships`, `business_definitions`, `query_warnings`, and `ambiguities` can be injected into any LLM prompt or LangGraph node without rewriting retrieval logic.
- **Stage 5 (Caching)**: `schema_version` (`<structural_fingerprint>-<overlay_hash>`) automatically changes whenever Alembic models or curated overlays change, enabling deterministic cache invalidation.
- **Handling Schema Changes**:
  1. Update SQLAlchemy models and apply the Alembic migration.
  2. Add/update corresponding entries in `TABLE_OVERLAYS` (`schema_catalog.py`) and `GLOSSARY_TERMS` (`business_glossary.py`).
  3. Run `SchemaCatalogBuilder().build()` and verify `consistency_warnings == ()` and `drift_report.in_sync is True`.

---

## 5. Known Limitations (Stage 1)
- Deterministic keyword/glossary retrieval relies on explicit vocabulary and aliases; idiomatic phrasing or non-English multilingual queries in future phases will benefit from an LLM intent/translation pre-pass in Stage 2 or curated multilingual alias extensions.
- No SQL is generated or executed in Stage 1.
- `tenants` is marked `query_permitted = False` so LLM-generated SQL cannot enumerate tenants; server-side `tenant_id` injection will be enforced in Stage 3.
