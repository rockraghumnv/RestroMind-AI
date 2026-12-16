"""Verification tests for SQLAlchemy models, URL handling, and schema metadata."""

from __future__ import annotations

from sqlalchemy import Numeric

from backend.app.database import (
    AggregatorPayout,
    BankAccount,
    BankStatementTransaction,
    Base,
    CashHandlingAccount,
    CashUpiVariance,
    CateringInvoice,
    DailySale,
    IngestionBatch,
    Outlet,
    PaymentChannel,
    PettyCashExpense,
    PurchaseInvoice,
    Tenant,
    Vendor,
    VendorPayableSnapshot,
    normalize_database_url,
)


def test_all_expected_tables_registered() -> None:
    expected_tables = {
        "tenants",
        "ingestion_batches",
        "outlets",
        "bank_accounts",
        "payment_channels",
        "cash_handling_accounts",
        "daily_sales",
        "catering_invoices",
        "aggregator_payouts",
        "vendors",
        "purchase_invoices",
        "vendor_payable_snapshots",
        "petty_cash_expenses",
        "cash_upi_variances",
        "bank_statement_transactions",
    }
    assert expected_tables == set(Base.metadata.tables.keys())


def test_tenant_isolation_columns_present_on_all_tenant_owned_tables() -> None:
    tenant_owned = set(Base.metadata.tables.keys()) - {"tenants"}
    for table_name in tenant_owned:
        table = Base.metadata.tables[table_name]
        assert "tenant_id" in table.c, f"{table_name} missing tenant_id"
        assert not table.c.tenant_id.nullable, f"{table_name}.tenant_id must be NOT NULL"


def test_monetary_columns_use_numeric_not_float() -> None:
    monetary_models = [
        (BankAccount, ["opening_balance"]),
        (CashHandlingAccount, ["opening_balance"]),
        (
            DailySale,
            [
                "gross_sales",
                "discounts",
                "loyalty_redeemed",
                "net_sales",
                "gst_at_5_percent",
                "total_billed",
                "cash_amount",
                "upi_amount",
                "card_amount",
                "collected_by_aggregator_on_credit",
                "aggregator_commission",
                "gst_on_commission",
                "penalties",
            ],
        ),
        (
            CateringInvoice,
            [
                "rate_per_plate",
                "gross_amount",
                "discount_amount",
                "net_amount",
                "gst_at_5_percent",
                "invoice_total",
                "amount_received",
                "balance",
            ],
        ),
        (
            AggregatorPayout,
            [
                "net_order_value",
                "commission",
                "gst_on_commission_18_percent",
                "penalties",
                "ads_promotions",
                "tds_194_o",
                "payout_expected",
                "amount_received",
                "difference",
            ],
        ),
        (
            PurchaseInvoice,
            [
                "taxable_value",
                "gst_rate",
                "cgst",
                "sgst",
                "igst",
                "invoice_total",
                "amount_paid",
                "balance_due",
            ],
        ),
        (
            VendorPayableSnapshot,
            [
                "invoiced_amount",
                "paid_amount",
                "outstanding_amount",
                "not_yet_due",
                "overdue_1_30_days",
                "overdue_31_60_days",
                "overdue_61_90_days",
                "overdue_90_plus_days",
            ],
        ),
        (PettyCashExpense, ["amount"]),
        (
            CashUpiVariance,
            [
                "cash_as_per_pos",
                "upi_as_per_pos",
                "cash_counted_at_closing",
                "upi_as_per_payment_app_report",
                "cash_difference",
                "upi_difference",
                "net_difference",
            ],
        ),
        (BankStatementTransaction, ["withdrawal_dr", "deposit_cr", "balance"]),
    ]
    for model, cols in monetary_models:
        table = model.__table__
        for col_name in cols:
            assert isinstance(
                table.c[col_name].type, Numeric
            ), f"{table.name}.{col_name} must use Numeric"


def test_bank_statement_links_only_to_bank_accounts() -> None:
    fk_targets = {
        fk.column.table.name
        for fk in BankStatementTransaction.__table__.foreign_keys
    }
    assert fk_targets == {"tenants", "bank_accounts"}


def test_normalize_database_url_handles_at_in_password() -> None:
    raw = "postgresql+psycopg://user:p@ss@localhost:5434/restromind_dev"
    normalized = normalize_database_url(raw)
    assert normalized == "postgresql+psycopg://user:p%40ss@localhost:5434/restromind_dev"
    assert (
        normalize_database_url(
            "postgresql+psycopg://user:p%40ss@localhost:5434/restromind_dev"
        )
        == "postgresql+psycopg://user:p%40ss@localhost:5434/restromind_dev"
    )
    assert Tenant.__tablename__ == "tenants"
    assert Outlet.__tablename__ == "outlets"
    assert Vendor.__tablename__ == "vendors"
    assert PaymentChannel.__tablename__ == "payment_channels"
    assert IngestionBatch.__tablename__ == "ingestion_batches"
