"""Foreign-key relationship mapper, curated warnings, and deterministic join-path finder."""

from __future__ import annotations

from collections import deque
from dataclasses import asdict, dataclass, field
from typing import Any

from .schema_catalog import SchemaCatalog


@dataclass(frozen=True)
class RelationshipEdge:
    """Directed relationship derived from an actual database foreign key."""

    constraint_name: str
    source_table: str
    source_columns: tuple[str, ...]
    target_table: str
    target_columns: tuple[str, ...]
    cardinality: str  # "many_to_one" (child->parent) | "one_to_many" (parent->child)
    join_type_hint: str  # "INNER" | "LEFT"
    join_condition: str
    involves_tenant_identity: bool
    is_direct_tenant_fk: bool
    optional: bool
    aggregation_risk: str  # "none" | "fan_out_on_1_to_n" | "snapshot_duplication" | "double_counting_risk"
    cautions: tuple[str, ...] = ()


@dataclass(frozen=True)
class CuratedRelationshipWarning:
    """Domain-level join or accounting caution not captured by FK metadata alone."""

    warning_id: str
    tables_involved: tuple[str, ...]
    category: str  # "fan_out" | "double_counting" | "grain_mismatch" | "ck_consolidation" | "soft_link"
    message: str
    guidance: str
    is_enforced_fk: bool = False


@dataclass(frozen=True)
class JoinPath:
    """Ordered sequence of enforced FK edges connecting two tables."""

    source_table: str
    target_table: str
    edges: tuple[RelationshipEdge, ...]
    hop_count: int
    has_optional_hop: bool
    aggregation_risks: tuple[str, ...]
    summary: str


@dataclass(frozen=True)
class JoinPathResult:
    """All deterministic FK paths between two tables, flagging ambiguity explicitly."""

    source_table: str
    target_table: str
    connected: bool
    paths: tuple[JoinPath, ...]
    is_ambiguous: bool
    ambiguity_reason: str | None = None


CURATED_RELATIONSHIP_WARNINGS: tuple[CuratedRelationshipWarning, ...] = (
    CuratedRelationshipWarning(
        warning_id="MULTI_FACT_OUTLET_FANOUT",
        tables_involved=(
            "outlets",
            "daily_sales",
            "purchase_invoices",
            "petty_cash_expenses",
            "catering_invoices",
            "aggregator_payouts",
            "cash_upi_variances",
        ),
        category="fan_out",
        message="Joining two or more 1:N fact tables directly via outlets multiplies rows and inflates SUM() totals.",
        guidance="Aggregate each fact table independently by (tenant_id, outlet_id) in separate CTEs before joining.",
    ),
    CuratedRelationshipWarning(
        warning_id="VENDOR_SNAPSHOT_FANOUT",
        tables_involved=("vendors", "purchase_invoices", "vendor_payable_snapshots"),
        category="grain_mismatch",
        message="vendor_payable_snapshots holds point-in-time vendor balances (as_of_date), whereas purchase_invoices holds individual bills.",
        guidance="Pre-aggregate purchase_invoices by (tenant_id, vendor_id) before joining vendor_payable_snapshots, and filter snapshot queries to a single as_of_date.",
    ),
    CuratedRelationshipWarning(
        warning_id="SALES_VS_BANK_SETTLEMENT_DOUBLE_COUNT",
        tables_involved=("daily_sales", "bank_statement_transactions", "payment_channels"),
        category="double_counting",
        message="Bank statement credits (UPI SETTLEMENT, MERCHANT SETTL, CASH DEP, NEFT CR-SWIGGY/ZOMATO/catering) represent settlements of prior sales, not additional revenue.",
        guidance="Do not add bank_statement_transactions.deposit_cr to daily_sales.net_sales; there is intentionally no FK between daily_sales and bank_statement_transactions.",
    ),
    CuratedRelationshipWarning(
        warning_id="AGGREGATOR_PAYOUT_VS_POS_SALES",
        tables_involved=("daily_sales", "aggregator_payouts"),
        category="double_counting",
        message="aggregator_payouts.payout_expected/amount_received are weekly net settlements of Swiggy/Zomato POS sales already recorded in daily_sales.",
        guidance="Report aggregator payouts alongside POS sales as reconciliation/cash-realization metrics, never sum them with daily_sales.net_sales.",
    ),
    CuratedRelationshipWarning(
        warning_id="CATERING_POS_VS_INVOICES",
        tables_involved=("daily_sales", "catering_invoices"),
        category="double_counting",
        message="daily_sales (channel='Catering') and catering_invoices represent the same catering events at POS revenue vs B2B receivable/invoice grain.",
        guidance="Use daily_sales for total POS net_sales across channels and catering_invoices for client billing, credit aging, and receivable balances.",
    ),
    CuratedRelationshipWarning(
        warning_id="CK_BILL_TO_CONSOLIDATION",
        tables_involved=("outlets", "purchase_invoices"),
        category="ck_consolidation",
        message="Both 'Central Kitchen - Bommasandra' and 'Staff Canteen (CK)' purchase invoices map to the single 'CK' row in outlets.",
        guidance="Group or filter by purchase_invoices.bill_to_label when distinguishing Central Kitchen from Staff Canteen purchases.",
    ),
    CuratedRelationshipWarning(
        warning_id="SOFT_LINK_PURCHASE_TO_BANK",
        tables_involved=("purchase_invoices", "bank_statement_transactions"),
        category="soft_link",
        message="purchase_invoices.payment_ref matches bank_statement_transactions.ref_no in many cases, but is NOT an enforced FK (10 paid/part-paid bills have NULL payment_ref; 4 bank debits are multi-invoice batches).",
        guidance="Do not assume 1:1 join completeness; preserve NULL payment_ref rows and do not fabricate missing references.",
        is_enforced_fk=False,
    ),
    CuratedRelationshipWarning(
        warning_id="SOFT_LINK_AGGREGATOR_UTR_TO_BANK",
        tables_involved=("aggregator_payouts", "bank_statement_transactions"),
        category="soft_link",
        message="aggregator_payouts.utr appears inside bank_statement_transactions.narration on settled payouts (not as a separate FK; pending/unreceived payouts have NULL utr).",
        guidance="Treat narration/UTR matching as soft reconciliation only; bank narrations may be truncated.",
        is_enforced_fk=False,
    ),
)


def _format_join_condition(
    src_table: str,
    src_cols: tuple[str, ...],
    tgt_table: str,
    tgt_cols: tuple[str, ...],
) -> str:
    clauses = [
        f"{src_table}.{sc} = {tgt_table}.{tc}"
        for sc, tc in zip(src_cols, tgt_cols, strict=True)
    ]
    return " AND ".join(clauses)


def _classify_edge_risk(
    child_table: str, parent_table: str, direction: str, catalog: SchemaCatalog
) -> tuple[str, tuple[str, ...]]:
    cautions: list[str] = []
    if child_table == "vendor_payable_snapshots" or parent_table == "vendor_payable_snapshots":
        cautions.append(
            "vendor_payable_snapshots is a point-in-time snapshot; filter by as_of_date and aggregate transaction tables separately."
        )
        return "snapshot_duplication", tuple(cautions)

    if child_table == "purchase_invoices" and parent_table == "outlets":
        cautions.append(
            "Central Kitchen - Bommasandra and Staff Canteen (CK) both join to outlets.outlet_code='CK'; use bill_to_label to disaggregate."
        )

    if child_table == "bank_statement_transactions" and parent_table == "bank_accounts":
        cautions.append(
            "Bank statement includes is_opening_balance=true row and settlement credits; exclude opening balance from inflow/outflow sums."
        )

    if direction == "one_to_many":
        child_meta = catalog.get_table(child_table)
        if child_meta and child_meta.snapshot_nature in {"transactional", "snapshot"}:
            cautions.append(
                f"1:N expansion from {parent_table} to {child_table}; pre-aggregate {child_table} if joining alongside other fact tables."
            )
            return "fan_out_on_1_to_n", tuple(cautions)

    return "none", tuple(cautions)


class RelationshipMapper:
    """Extracts FK edges from SchemaCatalog and computes deterministic join paths."""

    def __init__(self, catalog: SchemaCatalog) -> None:
        self._catalog = catalog
        self._edges: list[RelationshipEdge] = []
        self._adjacency: dict[str, list[RelationshipEdge]] = {}
        self._build_graph()

    def _build_graph(self) -> None:
        for table_name, table in sorted(self._catalog.tables.items()):
            for fk in table.foreign_keys:
                non_tenant_cols = [c for c in fk.constrained_columns if c != "tenant_id"]
                optional = any(
                    table.columns[c].nullable for c in non_tenant_cols if c in table.columns
                )
                is_direct_tenant = (
                    fk.referred_table == "tenants"
                    and fk.constrained_columns == ("tenant_id",)
                )
                join_hint = "LEFT" if optional else "INNER"

                m2o_risk, m2o_cautions = _classify_edge_risk(
                    table_name, fk.referred_table, "many_to_one", self._catalog
                )
                forward_edge = RelationshipEdge(
                    constraint_name=fk.constraint_name,
                    source_table=table_name,
                    source_columns=fk.constrained_columns,
                    target_table=fk.referred_table,
                    target_columns=fk.referred_columns,
                    cardinality="many_to_one",
                    join_type_hint=join_hint,
                    join_condition=_format_join_condition(
                        table_name,
                        fk.constrained_columns,
                        fk.referred_table,
                        fk.referred_columns,
                    ),
                    involves_tenant_identity=fk.is_tenant_scoped,
                    is_direct_tenant_fk=is_direct_tenant,
                    optional=optional,
                    aggregation_risk=m2o_risk,
                    cautions=m2o_cautions,
                )

                o2m_risk, o2m_cautions = _classify_edge_risk(
                    table_name, fk.referred_table, "one_to_many", self._catalog
                )
                reverse_edge = RelationshipEdge(
                    constraint_name=fk.constraint_name,
                    source_table=fk.referred_table,
                    source_columns=fk.referred_columns,
                    target_table=table_name,
                    target_columns=fk.constrained_columns,
                    cardinality="one_to_many",
                    join_type_hint="LEFT",
                    join_condition=_format_join_condition(
                        fk.referred_table,
                        fk.referred_columns,
                        table_name,
                        fk.constrained_columns,
                    ),
                    involves_tenant_identity=fk.is_tenant_scoped,
                    is_direct_tenant_fk=is_direct_tenant,
                    optional=optional,
                    aggregation_risk=o2m_risk,
                    cautions=o2m_cautions,
                )

                self._edges.append(forward_edge)
                self._adjacency.setdefault(table_name, []).append(forward_edge)
                self._adjacency.setdefault(fk.referred_table, []).append(reverse_edge)

        for tbl in self._adjacency:
            self._adjacency[tbl].sort(
                key=lambda e: (e.target_table, e.constraint_name)
            )

    @property
    def foreign_key_edges(self) -> tuple[RelationshipEdge, ...]:
        """All child->parent foreign-key edges extracted from the catalog."""
        return tuple(self._edges)

    def get_edges_for_table(
        self, table_name: str, *, include_direct_tenant_fk: bool = False
    ) -> tuple[RelationshipEdge, ...]:
        """Return all outgoing/incoming FK edges connected to a given table."""
        edges = self._adjacency.get(table_name, [])
        if include_direct_tenant_fk:
            return tuple(edges)
        return tuple(e for e in edges if not e.is_direct_tenant_fk)

    def find_join_paths(
        self,
        source_table: str,
        target_table: str,
        *,
        max_hops: int = 3,
        exclude_tenant_hub: bool = True,
    ) -> JoinPathResult:
        """Find deterministic FK join paths between two tables without inventing links."""
        if source_table not in self._catalog.tables or target_table not in self._catalog.tables:
            return JoinPathResult(
                source_table=source_table,
                target_table=target_table,
                connected=False,
                paths=(),
                is_ambiguous=False,
            )

        if source_table == target_table:
            return JoinPathResult(
                source_table=source_table,
                target_table=target_table,
                connected=True,
                paths=(),
                is_ambiguous=False,
            )

        queue: deque[tuple[str, list[RelationshipEdge], set[str]]] = deque(
            [(source_table, [], {source_table})]
        )
        found_paths: list[JoinPath] = []

        while queue:
            current, path_edges, visited = queue.popleft()
            if len(path_edges) >= max_hops:
                continue

            for edge in self._adjacency.get(current, []):
                if exclude_tenant_hub and edge.is_direct_tenant_fk:
                    continue
                nxt = edge.target_table
                if nxt in visited:
                    continue
                next_edges = [*path_edges, edge]
                if nxt == target_table:
                    risks = tuple(
                        sorted(
                            {
                                e.aggregation_risk
                                for e in next_edges
                                if e.aggregation_risk != "none"
                            }
                        )
                    )
                    summary = " -> ".join(
                        [source_table, *(e.target_table for e in next_edges)]
                    )
                    found_paths.append(
                        JoinPath(
                            source_table=source_table,
                            target_table=target_table,
                            edges=tuple(next_edges),
                            hop_count=len(next_edges),
                            has_optional_hop=any(e.optional for e in next_edges),
                            aggregation_risks=risks,
                            summary=summary,
                        )
                    )
                else:
                    queue.append((nxt, next_edges, visited | {nxt}))

        found_paths.sort(key=lambda p: (p.hop_count, p.summary))
        is_ambiguous = len(found_paths) > 1
        ambiguity_reason: str | None = None
        if is_ambiguous:
            summaries = "; ".join(p.summary for p in found_paths)
            ambiguity_reason = (
                f"Multiple FK join paths exist between '{source_table}' and '{target_table}' "
                f"({summaries}). Path choice changes semantics (e.g. optional nullable intermediate FKs); "
                "do not silently pick without intent confirmation."
            )

        return JoinPathResult(
            source_table=source_table,
            target_table=target_table,
            connected=bool(found_paths),
            paths=tuple(found_paths),
            is_ambiguous=is_ambiguous,
            ambiguity_reason=ambiguity_reason,
        )

    def get_warnings_for_tables(
        self, tables: set[str] | list[str] | tuple[str, ...]
    ) -> tuple[CuratedRelationshipWarning, ...]:
        """Return curated warnings applicable to the given set of tables."""
        table_set = set(tables)
        relevant: list[CuratedRelationshipWarning] = []
        for w in CURATED_RELATIONSHIP_WARNINGS:
            overlap = table_set & set(w.tables_involved)
            if w.warning_id == "MULTI_FACT_OUTLET_FANOUT":
                fact_overlap = table_set & {
                    "daily_sales",
                    "purchase_invoices",
                    "petty_cash_expenses",
                    "catering_invoices",
                    "aggregator_payouts",
                    "cash_upi_variances",
                }
                if len(fact_overlap) >= 2:
                    relevant.append(w)
            elif len(overlap) >= 2 or (
                w.warning_id == "CK_BILL_TO_CONSOLIDATION"
                and "purchase_invoices" in table_set
            ):
                relevant.append(w)
        return tuple(relevant)

    def to_dict(self) -> dict[str, Any]:
        """Serialize edges and curated warnings cleanly."""
        return {
            "foreign_key_edges": [asdict(e) for e in self._edges],
            "curated_warnings": [asdict(w) for w in CURATED_RELATIONSHIP_WARNINGS],
        }
