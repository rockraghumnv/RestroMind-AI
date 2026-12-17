"""Stage 2 Context Analyzer supporting both LLM (two-call) and deterministic (one-call) context preparation."""

from __future__ import annotations

import logging
from typing import Any

from ..context.context_builder import ContextBuilder, LLMContextPayload
from ..context.context_retriever import RetrievalConfig
from ..context.relationship_mapper import RelationshipMapper
from ..context.schema_catalog import CatalogTable, SchemaCatalog
from ..providers.base import LLMProvider, ProviderError, ProviderResponseError, TokenUsage
from .exceptions import (
    ContextAnalysisError,
    InvalidModelOutputError,
    ProviderExecutionError,
    SchemaGroundingError,
)
from .local_cache import SchemaVersionLocalCache
from .models import (
    AmbiguityItem,
    AnalyzedContext,
    ColumnSummary,
    ContextSelectionDecision,
    QuestionAnalysis,
)
from .prompts import build_context_analysis_messages

logger = logging.getLogger(__name__)

_ESSENTIAL_COLUMNS_BY_TABLE: dict[str, tuple[str, ...]] = {
    "outlets": ("id", "tenant_id", "outlet_code", "outlet_name", "is_central_kitchen"),
    "daily_sales": ("id", "tenant_id", "outlet_id", "sale_date", "channel", "net_sales", "gross_sales"),
    "purchase_invoices": (
        "id",
        "tenant_id",
        "outlet_id",
        "vendor_id",
        "invoice_date",
        "due_date",
        "bill_to_label",
        "invoice_total",
        "amount_paid",
        "balance_due",
    ),
    "aggregator_payouts": (
        "id",
        "tenant_id",
        "outlet_id",
        "aggregator",
        "settlement_id",
        "payout_date",
        "period_from",
        "period_to",
        "payout_expected",
        "amount_received",
        "difference",
        "status",
    ),
    "vendors": ("id", "tenant_id", "vendor_code", "vendor_name", "status"),
    "vendor_payable_snapshots": (
        "id",
        "tenant_id",
        "vendor_id",
        "as_of_date",
        "outstanding_amount",
        "not_yet_due",
        "overdue_1_30_days",
        "overdue_31_60_days",
        "overdue_61_90_days",
        "overdue_90_plus_days",
    ),
    "catering_invoices": (
        "id",
        "tenant_id",
        "outlet_id",
        "invoice_no",
        "invoice_date",
        "event_date",
        "due_date",
        "client_name",
        "invoice_total",
        "amount_received",
        "balance",
        "status",
    ),
    "petty_cash_expenses": ("id", "tenant_id", "outlet_id", "expense_date", "amount", "item"),
    "cash_upi_variances": (
        "id",
        "tenant_id",
        "outlet_id",
        "variance_date",
        "cash_difference",
        "upi_difference",
        "net_difference",
    ),
    "bank_accounts": ("id", "tenant_id", "account_name", "bank_name", "opening_balance"),
    "bank_statement_transactions": (
        "id",
        "tenant_id",
        "bank_account_id",
        "txn_date",
        "line_sequence",
        "narration",
        "ref_no",
        "withdrawal_dr",
        "deposit_cr",
        "balance",
        "is_opening_balance",
    ),
}


def _supplement_essential_columns(
    payload: LLMContextPayload,
    catalog_tables: dict[str, CatalogTable],
) -> dict[str, list[dict[str, Any]]]:
    """Ensure key structural, date, and metric columns exist alongside retrieved columns."""
    present: dict[str, set[str]] = {}
    for col in payload.relevant_columns:
        present.setdefault(col["table_name"], set()).add(col["column_name"])

    extras: dict[str, list[dict[str, Any]]] = {}
    for tbl in payload.relevant_tables:
        tname = tbl["table_name"]
        cat_tbl = catalog_tables.get(tname)
        if not cat_tbl:
            continue
        for cname in _ESSENTIAL_COLUMNS_BY_TABLE.get(tname, ()):
            if cname in present.get(tname, set()):
                continue
            cat_col = cat_tbl.columns.get(cname)
            if cat_col is None:
                continue
            extras.setdefault(tname, []).append(
                {
                    "column_name": cat_col.name,
                    "data_type": cat_col.pg_type or cat_col.data_type,
                    "nullable": cat_col.nullable,
                    "semantic_role": cat_col.semantic_role,
                }
            )
    return extras


def _dedupe_ambiguities(items: list[AmbiguityItem]) -> list[AmbiguityItem]:
    seen: dict[str, AmbiguityItem] = {}
    for item in items:
        existing = seen.get(item.code)
        if existing is None or (item.blocking and not existing.blocking):
            seen[item.code] = item
    return list(seen.values())


def _is_warning_relevant(warning: str, selected_set: set[str], q_low: str) -> bool:
    low = warning.lower()
    if "cash-handling accounts" in low and "cash_handling_accounts" not in selected_set:
        return False
    if "payment_ref" in low and "bank_statement_transactions" not in selected_set and "paid" not in q_low:
        return False
    if "bank disbursements" in low and "bank_statement_transactions" not in selected_set:
        return False
    return True


def _build_local_decision(
    question_analysis: QuestionAnalysis,
    payload: LLMContextPayload,
    extra_columns: dict[str, list[dict[str, Any]]],
) -> ContextSelectionDecision:
    """Deterministically select verified schema objects for one-call SQL generation."""
    q_low = question_analysis.original_question.lower()
    candidate_tables = [t["table_name"] for t in payload.relevant_tables]

    # Prune incidental intermediate `cash_handling_accounts` when asking purely for
    # outlet-level metrics (direct 1-hop outlet FKs connect cleanly without fan-out ambiguity).
    explicit_cash_account = any(
        w in q_low for w in ("cash account", "cash-handling", "cash handling", "cashier", "custodian")
    )
    selected_tables = [
        t
        for t in candidate_tables
        if not (t == "cash_handling_accounts" and not explicit_cash_account and "outlets" in candidate_tables)
    ]
    selected_set = set(selected_tables)

    selected_cols: dict[str, list[str]] = {}
    for col in payload.relevant_columns:
        tname = col["table_name"]
        if tname in selected_set:
            selected_cols.setdefault(tname, []).append(col["column_name"])
    for tname, cols in extra_columns.items():
        if tname in selected_set:
            existing = set(selected_cols.get(tname, []))
            for c in cols:
                if c["column_name"] not in existing:
                    selected_cols.setdefault(tname, []).append(c["column_name"])

    selected_rels = [
        r["constraint_name"]
        for r in payload.relationships
        if r["source_table"] in selected_set and r["target_table"] in selected_set
    ]

    nature_by_table = {t["table_name"]: t["snapshot_nature"] for t in payload.relevant_tables}
    fact_count = sum(1 for t in selected_tables if nature_by_table.get(t) == "transactional")
    has_snapshot = any(nature_by_table.get(t) == "snapshot" for t in selected_tables)

    if has_snapshot:
        grain = "latest_snapshot_date"
    elif fact_count >= 2:
        grain = "independent_cte_per_fact"
    elif question_analysis.dimensions:
        grain = f"grouped_by_{'_'.join(question_analysis.dimensions)}"
    else:
        grain = "filtered_detail_rows"

    blocking: list[AmbiguityItem] = []
    assumptions: list[str] = []

    for amb in payload.ambiguities:
        code = amb["code"]
        item = AmbiguityItem(
            code=code,
            message=amb["message"],
            involved_tables=list(amb.get("involved_tables", [])),
            clarification_options=list(amb.get("clarification_options", [])),
            blocking=True,
        )
        if code in {"AMBIGUOUS_CATERING_SOURCE", "NO_TABLES_MATCHED", "REVENUE_VS_SETTLEMENT_SEPARATION"}:
            blocking.append(item)
        elif code.startswith("AMBIGUOUS_JOIN_PATH::"):
            involved = set(amb.get("involved_tables", []))
            scoped_paths = [
                opt
                for opt in amb.get("clarification_options", [])
                if {node.strip() for node in opt.split("->")}.issubset(selected_set)
            ]
            if involved.issubset(selected_set) and len(scoped_paths) > 1:
                blocking.append(item)
        elif code == "AMBIGUOUS_VENDOR_PAYABLE_GRAIN":
            overdue_or_aging = any(w in q_low for w in ("overdue", "aging", "snapshot", "as of"))
            bill_specific = any(w in q_low for w in ("invoice", "bill", "by outlet"))
            if overdue_or_aging and "vendor_payable_snapshots" in selected_set and not bill_specific:
                assumptions.append(
                    "Resolved payable aging against latest vendor_payable_snapshots.as_of_date."
                )
            else:
                blocking.append(item)
        elif code == "CK_BILL_TO_CONSOLIDATION":
            assumptions.append(
                "outlets.outlet_code='CK' consolidates 'Central Kitchen - Bommasandra' and 'Staff Canteen (CK)'; split via purchase_invoices.bill_to_label."
            )

    return ContextSelectionDecision(
        selected_tables=selected_tables,
        selected_columns=selected_cols,
        selected_relationships=selected_rels,
        aggregation_grain=grain,
        blocking_ambiguities=blocking,
        non_blocking_assumptions=assumptions,
        reasoning="Deterministic local context preparation via Stage 1 ContextBuilder + SchemaCatalog.",
    )


class ContextAnalyzer:
    """Builds Stage 1 knowledge via ContextBuilder and prepares verified AnalyzedContext."""

    def __init__(
        self,
        context_builder: ContextBuilder,
        provider: LLMProvider | None = None,
        *,
        retrieval_config: RetrievalConfig | None = None,
        local_cache: SchemaVersionLocalCache | None = None,
    ) -> None:
        self._context_builder = context_builder
        self._provider = provider
        self._retrieval_config = retrieval_config
        self._cache = local_cache or SchemaVersionLocalCache()

    @property
    def local_cache(self) -> SchemaVersionLocalCache:
        return self._cache

    def _get_stage1_payload(self, question: str) -> LLMContextPayload:
        schema_version = self._context_builder.catalog.schema_version
        self._cache.invalidate_on_version_change(schema_version)

        cfg_key = repr(self._retrieval_config)
        cache_key = f"stage1::{question.strip().lower()}::{cfg_key}"
        cached = self._cache.get(schema_version, cache_key)
        if cached is not None:
            return cached

        try:
            payload = self._context_builder.build_context(
                question, config=self._retrieval_config
            )
        except Exception as exc:
            raise ContextAnalysisError(
                f"Stage 1 ContextBuilder failed: {exc}"
            ) from exc

        self._cache.set(schema_version, cache_key, payload)
        return payload

    def analyze_local(self, question_analysis: QuestionAnalysis) -> AnalyzedContext:
        """Prepare verified AnalyzedContext deterministically (zero LLM calls)."""
        question = question_analysis.original_question
        payload = self._get_stage1_payload(question)
        catalog = self._context_builder.catalog
        mapper = self._context_builder.relationship_mapper
        extra_columns = _supplement_essential_columns(payload, catalog.tables)
        decision = _build_local_decision(question_analysis, payload, extra_columns)
        return self._finalize_analyzed_context(
            question_analysis=question_analysis,
            payload=payload,
            decision=decision,
            catalog=catalog,
            mapper=mapper,
            llm_usage=None,
        )

    def analyze(self, question_analysis: QuestionAnalysis) -> AnalyzedContext:
        """Retrieve Stage 1 context, run Call 1 LLM selection, and verify against SchemaCatalog."""
        if self._provider is None:
            return self.analyze_local(question_analysis)

        question = question_analysis.original_question
        payload = self._get_stage1_payload(question)
        catalog = self._context_builder.catalog
        mapper = self._context_builder.relationship_mapper
        extra_columns = _supplement_essential_columns(payload, catalog.tables)

        messages = build_context_analysis_messages(
            question,
            question_analysis,
            payload,
            extra_columns=extra_columns,
        )

        try:
            decision, llm_resp = self._provider.generate_structured(
                messages,
                ContextSelectionDecision,
            )
        except ProviderResponseError as exc:
            raise InvalidModelOutputError(
                f"Invalid structured context analysis from provider: {exc}"
            ) from exc
        except ProviderError as exc:
            raise ProviderExecutionError(
                f"Context analysis provider failure ({exc.provider_name}): {exc}"
            ) from exc

        return self._finalize_analyzed_context(
            question_analysis=question_analysis,
            payload=payload,
            decision=decision,
            catalog=catalog,
            mapper=mapper,
            llm_usage=llm_resp.usage,
        )

    def _finalize_analyzed_context(
        self,
        *,
        question_analysis: QuestionAnalysis,
        payload: LLMContextPayload,
        decision: ContextSelectionDecision,
        catalog: SchemaCatalog,
        mapper: RelationshipMapper,
        llm_usage: TokenUsage | None,
    ) -> AnalyzedContext:
        """Deterministically verify table/column grounding, relationships, and ambiguities."""
        verified_tables: list[str] = []
        verified_table_details: list[dict[str, Any]] = []
        verified_columns: list[ColumnSummary] = []

        for tname in decision.selected_tables:
            cat_tbl = catalog.get_table(tname)
            if cat_tbl is None:
                raise SchemaGroundingError(
                    f"Context analyzer selected unknown table {tname!r}."
                )
            if not cat_tbl.query_permitted:
                raise SchemaGroundingError(
                    f"Context analyzer selected restricted table {tname!r} (query_permitted=False)."
                )
            if tname not in verified_tables:
                verified_tables.append(tname)
                verified_table_details.append(
                    {
                        "table_name": cat_tbl.name,
                        "schema": cat_tbl.schema,
                        "domain": cat_tbl.domain,
                        "snapshot_nature": cat_tbl.snapshot_nature,
                        "grain_description": cat_tbl.grain_description,
                        "primary_key": list(cat_tbl.primary_key),
                        "has_tenant_id": cat_tbl.has_tenant_id,
                    }
                )

        selected_set = set(verified_tables)

        selected_rel_names = set(decision.selected_relationships)
        verified_relationships: list[dict[str, Any]] = []
        seen_rel_names: set[str] = set()
        for rel in payload.relationships:
            src, tgt = rel["source_table"], rel["target_table"]
            if src in selected_set and tgt in selected_set:
                if selected_rel_names and rel["constraint_name"] not in selected_rel_names:
                    continue
                if rel["constraint_name"] not in seen_rel_names:
                    seen_rel_names.add(rel["constraint_name"])
                    verified_relationships.append(rel)

        fk_cols_by_table: dict[str, list[str]] = {}
        for rel in verified_relationships:
            for col in rel.get("source_columns", []):
                fk_cols_by_table.setdefault(rel["source_table"], []).append(col)
            for col in rel.get("target_columns", []):
                fk_cols_by_table.setdefault(rel["target_table"], []).append(col)

        for tname in verified_tables:
            cat_tbl = catalog.tables[tname]
            requested_cols = decision.selected_columns.get(tname)
            if not requested_cols:
                requested_cols = [
                    c["column_name"]
                    for c in payload.relevant_columns
                    if c["table_name"] == tname
                ]
            seen_cols: set[str] = set()
            for cname in requested_cols:
                cat_col = cat_tbl.columns.get(cname)
                if cat_col is None:
                    raise SchemaGroundingError(
                        f"Context analyzer selected unknown column '{tname}.{cname}'."
                    )
                if cname in seen_cols:
                    continue
                seen_cols.add(cname)
                verified_columns.append(
                    ColumnSummary(
                        table_name=tname,
                        column_name=cat_col.name,
                        data_type=cat_col.data_type,
                        pg_type=cat_col.pg_type,
                        nullable=cat_col.nullable,
                        semantic_role=cat_col.semantic_role,
                        business_meaning=cat_col.business_meaning,
                    )
                )

            structural_keys: list[str] = []
            if cat_tbl.has_tenant_id:
                structural_keys.append("tenant_id")
            structural_keys.extend(cat_tbl.primary_key)
            structural_keys.extend(fk_cols_by_table.get(tname, ()))
            for skey in structural_keys:
                if skey in seen_cols or skey not in cat_tbl.columns:
                    continue
                seen_cols.add(skey)
                cat_col = cat_tbl.columns[skey]
                verified_columns.append(
                    ColumnSummary(
                        table_name=tname,
                        column_name=cat_col.name,
                        data_type=cat_col.data_type,
                        pg_type=cat_col.pg_type,
                        nullable=cat_col.nullable,
                        semantic_role=cat_col.semantic_role,
                        business_meaning=cat_col.business_meaning,
                    )
                )

        valid_join_paths: list[dict[str, Any]] = []
        for idx, src in enumerate(verified_tables):
            for tgt in verified_tables[idx + 1 :]:
                jp = mapper.find_join_paths(src, tgt, max_hops=3)
                scoped_paths = [
                    p
                    for p in jp.paths
                    if all(e.target_table in selected_set for e in p.edges)
                ]
                if scoped_paths:
                    valid_join_paths.append(
                        {
                            "source_table": src,
                            "target_table": tgt,
                            "paths": [p.summary for p in scoped_paths],
                            "is_ambiguous_within_selection": len(scoped_paths) > 1,
                        }
                    )

        q_low = question_analysis.original_question.lower()
        rel_warnings = mapper.get_warnings_for_tables(selected_set)
        warnings: list[str] = [
            w for w in payload.query_warnings if _is_warning_relevant(w, selected_set, q_low)
        ]
        for rw in rel_warnings:
            combined = f"{rw.message} {rw.guidance}"
            if combined not in warnings and _is_warning_relevant(combined, selected_set, q_low):
                warnings.append(combined)

        blocking_list = [
            AmbiguityItem(
                code=a.code,
                message=a.message,
                involved_tables=a.involved_tables,
                clarification_options=a.clarification_options,
                blocking=True,
            )
            for a in decision.blocking_ambiguities
        ]
        if not verified_tables and not blocking_list:
            blocking_list.append(
                AmbiguityItem(
                    code="NO_TABLES_MATCHED",
                    message="No query-permitted database tables could be grounded for the question.",
                    involved_tables=[],
                    clarification_options=[
                        "Specify domain terms such as sales, purchases, vendor payables, catering, aggregator payouts, petty cash, or bank statement."
                    ],
                    blocking=True,
                )
            )

        blocking_codes = {b.code for b in blocking_list}
        advisory_list: list[AmbiguityItem] = []
        for raw_amb in payload.ambiguities:
            code = raw_amb["code"]
            if code in blocking_codes:
                continue
            involved = [t for t in raw_amb.get("involved_tables", []) if t in selected_set or not t]
            if code.startswith("AMBIGUOUS_JOIN_PATH::"):
                scoped_opts = [
                    opt
                    for opt in raw_amb.get("clarification_options", [])
                    if {node.strip() for node in opt.split("->")}.issubset(selected_set)
                ]
                if len(involved) < 2 or len(scoped_opts) <= 1:
                    continue
            advisory_list.append(
                AmbiguityItem(
                    code=code,
                    message=raw_amb["message"],
                    involved_tables=list(raw_amb.get("involved_tables", [])),
                    clarification_options=list(raw_amb.get("clarification_options", [])),
                    blocking=False,
                )
            )

        all_ambiguities = _dedupe_ambiguities([*blocking_list, *advisory_list])

        logger.info(
            "Stage 2 context prepared mode=%s schema_version=%s tables=%s blocking_ambiguities=%s",
            "llm" if llm_usage is not None else "deterministic_local",
            payload.schema_version,
            verified_tables,
            [b.code for b in blocking_list],
        )

        return AnalyzedContext(
            schema_version=payload.schema_version,
            question=payload.question,
            question_analysis=question_analysis,
            relevant_tables=verified_tables,
            table_details=verified_table_details,
            relevant_columns=verified_columns,
            relationships=verified_relationships,
            valid_join_paths=valid_join_paths,
            business_definitions=list(payload.business_definitions),
            aggregation_grain=decision.aggregation_grain,
            warnings=warnings,
            ambiguities=all_ambiguities,
            blocking_ambiguities=blocking_list,
            non_blocking_assumptions=list(decision.non_blocking_assumptions),
            analysis_reasoning=decision.reasoning,
            llm_usage=llm_usage,
        )
