"""Tests for BusinessGlossary definitions, search, and financial guardrails."""

from __future__ import annotations

from backend.app.analytics_engine.context.business_glossary import BusinessGlossary


def test_required_financial_and_domain_terms_present() -> None:
    glossary = BusinessGlossary()
    required_terms = [
        "Gross sales",
        "Net sales",
        "Discounts",
        "Purchase invoice amount",
        "Amount paid",
        "Balance due",
        "Vendor outstanding",
        "Catering receivables",
        "Aggregator payouts",
        "Aggregator short receipts",
        "Bank inflows",
        "Bank outflows",
        "Bank closing balance",
        "Cash-UPI variance",
        "Outlet",
        "Payment channel",
        "Cash-handling account",
        "Ingestion batch",
        "Tenant",
    ]
    for name in required_terms:
        term = glossary.get_term(name)
        assert term is not None, f"Missing glossary term: {name}"
        assert term.definition
        assert term.relevant_tables
        assert term.measure_type in {
            "transaction_flow",
            "point_in_time_snapshot",
            "master_entity",
            "reconciliation_metric",
            "provenance_entity",
        }


def test_global_financial_rules_present() -> None:
    glossary = BusinessGlossary()
    rules_text = " ".join(glossary.global_financial_rules).lower()
    assert "bank settlement" in rules_text
    assert "net profit" in rules_text
    assert "vendor_payable_snapshots" in rules_text
    assert "null" in rules_text


def test_glossary_search_retrieves_relevant_terms_deterministically() -> None:
    glossary = BusinessGlossary()
    hits = glossary.search("What is our bank closing balance and inflows?")
    names = [t.canonical_name for _, t in hits]
    assert names[0] == "Bank closing balance"
    assert "Bank inflows" in names
    assert "Net sales" not in names
