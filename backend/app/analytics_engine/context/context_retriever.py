"""Deterministic context retriever selecting relevant tables, columns, joins, and rules."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from .business_glossary import BusinessGlossary, GlossaryTerm
from .relationship_mapper import (
    CuratedRelationshipWarning,
    JoinPathResult,
    RelationshipEdge,
    RelationshipMapper,
)
from .schema_catalog import CatalogColumn, CatalogTable, SchemaCatalog

_STOPWORDS: frozenset[str] = frozenset(
    {
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "by",
        "compare",
        "do",
        "each",
        "for",
        "from",
        "get",
        "give",
        "how",
        "in",
        "into",
        "is",
        "it",
        "list",
        "many",
        "me",
        "much",
        "of",
        "on",
        "or",
        "our",
        "per",
        "right",
        "now",
        "show",
        "the",
        "to",
        "total",
        "what",
        "when",
        "where",
        "which",
        "who",
        "with",
        "across",
        "all",
        "between",
    }
)


def _tokenize(text: str) -> set[str]:
    raw_tokens = re.findall(r"[a-z0-9_]+", text.lower())
    tokens: set[str] = set()
    for tok in raw_tokens:
        if tok in _STOPWORDS or len(tok) < 2:
            continue
        tokens.add(tok)
        if tok.endswith("ies") and len(tok) > 4:
            tokens.add(f"{tok[:-3]}y")
        elif tok.endswith("es") and len(tok) > 4:
            tokens.add(tok[:-2])
        elif tok.endswith("s") and len(tok) > 3:
            tokens.add(tok[:-1])
    return tokens


@dataclass(frozen=True)
class RetrievalConfig:
    """Configurable deterministic retrieval limits to bound prompt context size."""

    max_tables: int = 5
    max_columns_per_table: int = 12
    max_glossary_terms: int = 8
    max_relationships: int = 10
    max_warnings: int = 10
    min_table_score: int = 4
    relative_score_ratio: float = 0.22
    include_bridge_tables: bool = True

    def __post_init__(self) -> None:
        if self.max_tables < 1:
            raise ValueError("max_tables must be >= 1")
        if self.max_columns_per_table < 1:
            raise ValueError("max_columns_per_table must be >= 1")
        if self.max_glossary_terms < 0:
            raise ValueError("max_glossary_terms must be >= 0")


@dataclass(frozen=True)
class RetrievedColumn:
    """Selected column metadata with relevance score."""

    table_name: str
    column: CatalogColumn
    score: int


@dataclass(frozen=True)
class AmbiguityNote:
    """Structured ambiguity or multi-interpretation note detected for a question."""

    code: str
    message: str
    involved_tables: tuple[str, ...]
    clarification_options: tuple[str, ...]


@dataclass(frozen=True)
class RetrievalResult:
    """Deterministic output produced by ContextRetriever."""

    question: str
    selected_tables: tuple[CatalogTable, ...]
    table_scores: dict[str, int]
    selected_columns: tuple[RetrievedColumn, ...]
    relationships: tuple[RelationshipEdge, ...]
    join_paths: tuple[JoinPathResult, ...]
    glossary_terms: tuple[GlossaryTerm, ...]
    warnings: tuple[str, ...]
    relationship_warnings: tuple[CuratedRelationshipWarning, ...]
    ambiguities: tuple[AmbiguityNote, ...]
    truncated: bool = False


class ContextRetriever:
    """Deterministic keyword, glossary, domain, and FK-based context retriever."""

    def __init__(
        self,
        catalog: SchemaCatalog,
        relationship_mapper: RelationshipMapper,
        glossary: BusinessGlossary,
    ) -> None:
        self._catalog = catalog
        self._mapper = relationship_mapper
        self._glossary = glossary

    def retrieve(
        self,
        question: str,
        *,
        config: RetrievalConfig | None = None,
    ) -> RetrievalResult:
        """Retrieve only relevant tables, columns, relationships, and rules."""
        cfg = config or RetrievalConfig()
        q_norm = " ".join(question.lower().split())
        q_tokens = _tokenize(question)

        # 1. Score glossary terms deterministically
        matched_glossary = self._glossary.search(question)
        table_scores: dict[str, int] = {
            tname: 0 for tname, tbl in self._catalog.tables.items() if tbl.query_permitted
        }

        for g_score, term in matched_glossary:
            for idx, tbl_name in enumerate(term.relevant_tables):
                if tbl_name in table_scores:
                    # Primary table of term gets stronger boost than secondary dimensions
                    boost = g_score * (2 if idx == 0 else 1)
                    table_scores[tbl_name] += boost

        # 2. Score queryable tables by table name, keywords, domain, and columns
        for tname, tbl in self._catalog.tables.items():
            if not tbl.query_permitted:
                continue
            tname_words = set(tname.split("_"))
            if tname.replace("_", " ") in q_norm:
                table_scores[tname] += 12
            if tname_words & q_tokens:
                table_scores[tname] += 5 * len(tname_words & q_tokens)

            for kw in tbl.keywords:
                kw_low = kw.lower()
                if " " in kw_low:
                    if kw_low in q_norm:
                        table_scores[tname] += 12
                elif _tokenize(kw_low) & q_tokens:
                    table_scores[tname] += 5

            if tbl.domain in q_tokens:
                table_scores[tname] += 5

            for cname, col in tbl.columns.items():
                if cname in {"id", "tenant_id", "created_at", "updated_at", "outlet_id"}:
                    continue
                if cname.replace("_", " ") in q_norm:
                    table_scores[tname] += 8
                elif _tokenize(cname) & q_tokens:
                    # Avoid letting generic single words ('balance', 'channel', 'closing')
                    # pull unrelated tables when a stronger phrase already matched elsewhere.
                    if cname in {"balance", "channel", "status", "remarks"}:
                        table_scores[tname] += 1
                    else:
                        table_scores[tname] += 3

        # 3. Rank candidate tables above absolute and relative relevance thresholds
        max_score = max(table_scores.values(), default=0)
        dynamic_floor = max(cfg.min_table_score, int(max_score * cfg.relative_score_ratio))
        ranked = sorted(
            (
                (score, tname)
                for tname, score in table_scores.items()
                if score >= dynamic_floor
            ),
            key=lambda item: (-item[0], item[1]),
        )

        truncated = len(ranked) > cfg.max_tables
        selected_names = [tname for _, tname in ranked[: cfg.max_tables]]
        selected_set = set(selected_names)

        # 4. Deterministic FK bridge expansion (only if needed to connect selected tables,
        # without dragging in unrelated fact tables)
        if cfg.include_bridge_tables and len(selected_names) >= 2 and len(selected_names) < cfg.max_tables:
            bridges = self._find_required_bridges(selected_names)
            for bname in bridges:
                if bname not in selected_set and len(selected_names) < cfg.max_tables:
                    selected_names.append(bname)
                    selected_set.add(bname)

        selected_names.sort(key=lambda n: (-table_scores.get(n, 0), n))
        selected_tables = tuple(self._catalog.tables[n] for n in selected_names)

        # 5. Select relevant columns per selected table (respecting max_columns_per_table)
        selected_columns: list[RetrievedColumn] = []
        for tbl in selected_tables:
            col_ranked: list[tuple[int, str, CatalogColumn]] = []
            for cname, col in tbl.columns.items():
                cscore = self._score_column(tbl.name, col, q_norm, q_tokens, matched_glossary)
                col_ranked.append((cscore, cname, col))
            col_ranked.sort(key=lambda item: (-item[0], item[1]))
            for cscore, _, col in col_ranked[: cfg.max_columns_per_table]:
                selected_columns.append(
                    RetrievedColumn(table_name=tbl.name, column=col, score=cscore)
                )

        # 6. Collect FK edges strictly connecting the selected tables + join path analysis
        relationships: list[RelationshipEdge] = []
        seen_rel_keys: set[tuple[str, str, str]] = set()
        join_paths: list[JoinPathResult] = []
        for i, src in enumerate(selected_names):
            for tgt in selected_names[i + 1 :]:
                jp = self._mapper.find_join_paths(src, tgt, max_hops=3)
                if jp.connected:
                    join_paths.append(jp)
                    for edge in self._mapper.get_edges_for_table(src):
                        if edge.target_table == tgt:
                            rkey = (edge.constraint_name, edge.source_table, edge.target_table)
                            if rkey not in seen_rel_keys:
                                seen_rel_keys.add(rkey)
                                relationships.append(edge)

        relationships.sort(key=lambda e: (e.source_table, e.target_table, e.constraint_name))
        if len(relationships) > cfg.max_relationships:
            truncated = True
            relationships = relationships[: cfg.max_relationships]

        # 7. Gather glossary terms for matched terms + primary-table terms
        term_scores: dict[str, tuple[int, GlossaryTerm]] = {}
        for g_score, term in matched_glossary:
            # Keep matched terms whose primary table was selected OR whose full canonical/alias phrase matched
            primary_tbl = term.relevant_tables[0] if term.relevant_tables else None
            if (primary_tbl in selected_set) or g_score >= 8:
                term_scores[term.canonical_name] = (g_score + 5, term)
        for term in self._glossary.terms_for_tables(selected_set, primary_only=True):
            if term.canonical_name not in term_scores:
                term_scores[term.canonical_name] = (1, term)
        ranked_terms = sorted(
            term_scores.values(), key=lambda item: (-item[0], item[1].canonical_name)
        )
        if len(ranked_terms) > cfg.max_glossary_terms:
            truncated = True
        final_terms = tuple(t for _, t in ranked_terms[: cfg.max_glossary_terms])

        # 8. Gather contextual, non-redundant relationship, business, and column warnings
        rel_warnings = self._mapper.get_warnings_for_tables(selected_set)
        warning_msgs: list[str] = []
        seen_msgs: set[str] = set()
        seen_topics: set[str] = set()

        def _add_warn(msg: str, topic: str | None = None) -> None:
            if topic and topic in seen_topics:
                return
            if msg not in seen_msgs:
                seen_msgs.add(msg)
                if topic:
                    seen_topics.add(topic)
                warning_msgs.append(msg)

        for rw in rel_warnings:
            _add_warn(f"{rw.message} {rw.guidance}", topic=rw.warning_id)

        # Only surface glossary warnings for terms that actually matched the question
        # (score > 1), plus cross-table profit guardrail when both sales & purchases exist.
        matched_term_names = {t.canonical_name for _, t in matched_glossary}
        for term in final_terms:
            if term.canonical_name not in matched_term_names:
                continue
            for w in term.warnings:
                topic = self._warning_topic(w)
                _add_warn(w, topic=topic)

        if (
            {"daily_sales", "purchase_invoices"}.issubset(selected_set)
            or ({"profit", "margin", "pnl"} & q_tokens)
        ):
            _add_warn(
                "Do not describe (net_sales - purchase_invoices) as net profit; purchase invoices exclude payroll, rent, power, GST, and petty cash.",
                topic="NET_PROFIT_MISINTERPRETATION",
            )

        for rc in selected_columns:
            # Skip daily_sales.channel catering caution unless catering is involved
            if (
                rc.table_name == "daily_sales"
                and rc.column.name == "channel"
                and "catering" not in q_tokens
                and "catering_invoices" not in selected_set
            ):
                continue
            for c_warn in rc.column.cautions:
                topic = self._warning_topic(f"{rc.table_name}.{rc.column.name}: {c_warn}")
                _add_warn(f"[{rc.table_name}.{rc.column.name}] {c_warn}", topic=topic)

        if selected_set:
            _add_warn(
                "All queries must filter tenant-owned tables by server-authenticated tenant_id; never infer tenant_id from user prompts.",
                topic="TENANT_ISOLATION_CONTEXT",
            )

        if len(warning_msgs) > cfg.max_warnings:
            truncated = True
            warning_msgs = warning_msgs[: cfg.max_warnings]

        # 9. Detect explicit semantic and join-path ambiguities
        ambiguities = self._detect_ambiguities(
            q_norm=q_norm,
            q_tokens=q_tokens,
            selected_set=selected_set,
            join_paths=join_paths,
        )

        return RetrievalResult(
            question=question,
            selected_tables=selected_tables,
            table_scores={k: v for k, v in table_scores.items() if k in selected_set},
            selected_columns=tuple(selected_columns),
            relationships=tuple(relationships),
            join_paths=tuple(join_paths),
            glossary_terms=final_terms,
            warnings=tuple(warning_msgs),
            relationship_warnings=rel_warnings,
            ambiguities=ambiguities,
            truncated=truncated,
        )

    def _find_required_bridges(self, selected_names: list[str]) -> list[str]:
        bridges: list[str] = []
        for i, src in enumerate(selected_names):
            for tgt in selected_names[i + 1 :]:
                jp = self._mapper.find_join_paths(src, tgt, max_hops=2)
                if jp.connected and jp.paths:
                    shortest = jp.paths[0]
                    if shortest.hop_count == 2:
                        mid = shortest.edges[0].target_table
                        mid_tbl = self._catalog.get_table(mid)
                        if (
                            mid_tbl
                            and mid_tbl.query_permitted
                            and mid_tbl.snapshot_nature == "master"
                            and mid not in bridges
                        ):
                            bridges.append(mid)
        return sorted(bridges)

    def _score_column(
        self,
        table_name: str,
        col: CatalogColumn,
        q_norm: str,
        q_tokens: set[str],
        matched_glossary: list[tuple[int, GlossaryTerm]],
    ) -> int:
        score = 0
        if col.primary_key or col.is_tenant_key or col.is_foreign_key:
            score += 5
        if col.name.replace("_", " ") in q_norm:
            score += 10
        elif _tokenize(col.name) & q_tokens:
            score += 6
        if _tokenize(col.description) & q_tokens:
            score += 2
        full_col = f"{table_name}.{col.name}"
        for g_score, term in matched_glossary:
            if full_col in term.relevant_columns:
                score += 6 + min(g_score, 5)
        if col.semantic_role in {"date", "amount", "status"}:
            score += 2
        if table_name == "purchase_invoices" and col.name == "bill_to_label":
            score += 4
        if table_name == "outlets" and col.name in {"outlet_code", "outlet_name"}:
            score += 5
        if table_name == "vendors" and col.name in {"vendor_code", "vendor_name"}:
            score += 5
        return score

    def _warning_topic(self, text: str) -> str | None:
        low = text.lower()
        if "bill_to_label" in low or "central kitchen - bommasandra" in low:
            return "CK_BILL_TO_CONSOLIDATION"
        if (
            "deposit_cr" in low
            or "settlement deposits" in low
            or "additional revenue" in low
            or "not new revenue" in low
            or "sales revenue" in low
        ):
            if "aggregator" in low and "daily_sales" not in low and "deposit_cr" not in low:
                return "AGGREGATOR_REVENUE_SEPARATION"
            return "SALES_VS_BANK_SETTLEMENT_DOUBLE_COUNT"
        if "truncated" in low and "narration" in low:
            return "TRUNCATED_BANK_NARRATION"
        if "catering_invoices.invoice_total" in low or "catering channel" in low:
            return "CATERING_POS_VS_INVOICES"
        if "sum(bank_statement_transactions.balance)" in low or "sum(balance)" in low:
            return "BANK_BALANCE_RUNNING"
        if "withdrawal_dr" in low:
            return "BANK_WITHDRAWAL_NULL"
        if "as_of_date" in low or "individual invoices" in low:
            return "VENDOR_SNAPSHOT_FANOUT"
        if "amount_received" in low and "pending" in low:
            return "AGGREGATOR_PENDING_NULL"
        return None

    def _detect_ambiguities(
        self,
        *,
        q_norm: str,
        q_tokens: set[str],
        selected_set: set[str],
        join_paths: list[JoinPathResult],
    ) -> tuple[AmbiguityNote, ...]:
        notes: list[AmbiguityNote] = []

        catering_invoice_intent = bool(
            {
                "invoice",
                "receivable",
                "unpaid",
                "overdue",
                "balance",
                "due",
                "client",
                "pax",
                "credit",
            }
            & q_tokens
        )
        catering_sales_intent = bool(
            {"sales", "revenue", "turnover", "pos", "channel", "order"} & q_tokens
        )
        if "catering" in q_tokens and (
            {"daily_sales", "catering_invoices"}.issubset(selected_set)
            or catering_sales_intent
            or not catering_invoice_intent
        ):
            notes.append(
                AmbiguityNote(
                    code="AMBIGUOUS_CATERING_SOURCE",
                    message=(
                        "Catering activity exists in both daily_sales (channel='Catering' POS revenue) "
                        "and catering_invoices (B2B event billing, credit terms, and receivables)."
                    ),
                    involved_tables=("daily_sales", "catering_invoices"),
                    clarification_options=(
                        "Use daily_sales WHERE channel = 'Catering' for POS net sales / GST.",
                        "Use catering_invoices for client-level billing, due dates, and open receivables.",
                    ),
                )
            )

        if (
            {"payable", "outstanding", "balance", "owe", "due"} & q_tokens
            and ({"vendor", "supplier"} & q_tokens or "vendor_payable_snapshots" in selected_set)
        ):
            notes.append(
                AmbiguityNote(
                    code="AMBIGUOUS_VENDOR_PAYABLE_GRAIN",
                    message=(
                        "Vendor payable balances can be sourced from point-in-time aging snapshots "
                        "(vendor_payable_snapshots) or aggregated from individual purchase bills (purchase_invoices)."
                    ),
                    involved_tables=("vendor_payable_snapshots", "purchase_invoices"),
                    clarification_options=(
                        "Use vendor_payable_snapshots (filtered to a single as_of_date) for aging buckets.",
                        "Use purchase_invoices.balance_due for bill-level or outlet-level breakdown.",
                    ),
                )
            )

        if "purchase_invoices" in selected_set and (
            "central kitchen" in q_norm
            or "staff canteen" in q_norm
            or "ck" in q_tokens
            or "outlet" in q_tokens
        ):
            notes.append(
                AmbiguityNote(
                    code="CK_BILL_TO_CONSOLIDATION",
                    message=(
                        "In outlets, a single 'CK' record covers both 'Central Kitchen - Bommasandra' "
                        "and 'Staff Canteen (CK)' purchase invoices."
                    ),
                    involved_tables=("outlets", "purchase_invoices"),
                    clarification_options=(
                        "Join on outlets.id for total CK facility spend.",
                        "Group or filter by purchase_invoices.bill_to_label to separate Central Kitchen from Staff Canteen.",
                    ),
                )
            )

        if (
            {"sales", "revenue"} & q_tokens
            and ({"bank", "deposit", "payout", "settlement"} & q_tokens)
        ):
            notes.append(
                AmbiguityNote(
                    code="REVENUE_VS_SETTLEMENT_SEPARATION",
                    message=(
                        "POS sales revenue (daily_sales.net_sales) and bank/aggregator settlements "
                        "(bank_statement_transactions.deposit_cr, aggregator_payouts) measure accrual revenue vs cash settlement."
                    ),
                    involved_tables=("daily_sales", "aggregator_payouts", "bank_statement_transactions"),
                    clarification_options=(
                        "Report daily_sales.net_sales for revenue.",
                        "Report aggregator_payouts / bank_statement_transactions separately for settlement cash flow.",
                    ),
                )
            )

        for jp in join_paths:
            if jp.is_ambiguous and jp.ambiguity_reason:
                notes.append(
                    AmbiguityNote(
                        code=f"AMBIGUOUS_JOIN_PATH::{jp.source_table}__{jp.target_table}",
                        message=jp.ambiguity_reason,
                        involved_tables=(jp.source_table, jp.target_table),
                        clarification_options=tuple(p.summary for p in jp.paths),
                    )
                )

        if not selected_set:
            notes.append(
                AmbiguityNote(
                    code="NO_TABLES_MATCHED",
                    message="No specific database domain matched the question above minimum relevance threshold.",
                    involved_tables=(),
                    clarification_options=(
                        "Specify domain terms such as sales, purchases, vendor payables, catering, aggregator payouts, petty cash, variance, or bank statement.",
                    ),
                )
            )

        return tuple(notes)
