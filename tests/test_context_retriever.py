"""Tests for deterministic ContextRetriever domain selection, filtering, and limits."""

from __future__ import annotations

from backend.app.analytics_engine.context.business_glossary import BusinessGlossary
from backend.app.analytics_engine.context.context_retriever import (
    ContextRetriever,
    RetrievalConfig,
)
from backend.app.analytics_engine.context.relationship_mapper import RelationshipMapper
from backend.app.analytics_engine.context.schema_catalog import SchemaCatalogBuilder


def _make_retriever() -> ContextRetriever:
    catalog = SchemaCatalogBuilder().build(include_live_db=False)
    mapper = RelationshipMapper(catalog)
    glossary = BusinessGlossary()
    return ContextRetriever(catalog, mapper, glossary)


def test_purchases_across_outlets_excludes_irrelevant_tables() -> None:
    retriever = _make_retriever()
    result = retriever.retrieve("Compare purchases across outlets")

    selected = {t.name for t in result.selected_tables}
    assert "purchase_invoices" in selected
    assert "outlets" in selected
    assert "bank_statement_transactions" not in selected
    assert "petty_cash_expenses" not in selected
    assert "catering_invoices" not in selected
    assert "daily_sales" not in selected

    amb_codes = {a.code for a in result.ambiguities}
    assert "CK_BILL_TO_CONSOLIDATION" in amb_codes


def test_restricted_tenants_table_never_retrieved() -> None:
    retriever = _make_retriever()
    result = retriever.retrieve("Show tenant organization list and net sales")

    selected = {t.name for t in result.selected_tables}
    assert "tenants" not in selected
    assert "daily_sales" in selected


def test_catering_and_vendor_payable_ambiguities_surfaced() -> None:
    retriever = _make_retriever()

    cat_res = retriever.retrieve("Show catering revenue and unpaid catering balances")
    assert "AMBIGUOUS_CATERING_SOURCE" in {a.code for a in cat_res.ambiguities}

    vend_res = retriever.retrieve("How much do we owe vendors right now, and what is overdue?")
    assert "AMBIGUOUS_VENDOR_PAYABLE_GRAIN" in {a.code for a in vend_res.ambiguities}


def test_catering_unambiguous_invoices_does_not_flag_source_ambiguity() -> None:
    retriever = _make_retriever()

    inv_res = retriever.retrieve("Show unpaid catering invoices")
    assert [t.name for t in inv_res.selected_tables] == ["catering_invoices"]
    assert "AMBIGUOUS_CATERING_SOURCE" not in {a.code for a in inv_res.ambiguities}

    sales_res = retriever.retrieve("Show catering sales")
    assert "AMBIGUOUS_CATERING_SOURCE" in {a.code for a in sales_res.ambiguities}


def test_warnings_are_contextual_and_non_redundant() -> None:
    retriever = _make_retriever()

    sales_res = retriever.retrieve("What are net sales by outlet and channel in October 2026?")
    sales_warn_text = " ".join(sales_res.warnings).lower()
    assert "central kitchen - bommasandra" not in sales_warn_text
    assert "net profit" not in sales_warn_text
    assert sum("tenant_id" in w for w in sales_res.warnings) == 1

    purch_res = retriever.retrieve("Compare purchases across outlets")
    assert sum("bill_to_label" in w for w in purch_res.warnings) == 1
    assert "net profit" not in " ".join(purch_res.warnings).lower()


def test_context_size_limits_respected() -> None:
    retriever = _make_retriever()
    cfg = RetrievalConfig(
        max_tables=1,
        max_columns_per_table=3,
        max_glossary_terms=2,
        max_warnings=2,
    )
    result = retriever.retrieve("Show cash and UPI closing shortages by cashier and outlet", config=cfg)

    assert len(result.selected_tables) <= 1
    assert len(result.selected_columns) <= 3
    assert len(result.glossary_terms) <= 2
    assert len(result.warnings) <= 2
    assert result.truncated is True
