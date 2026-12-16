"""Verification tests for SQLAlchemy relationships, FKs, cardinality, and eager loading."""

from __future__ import annotations

from collections.abc import Generator
from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import inspect as sa_inspect, select
from sqlalchemy.orm import Session, joinedload, selectinload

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
    get_engine,
)


@pytest.fixture()
def db_session() -> Generator[Session, None, None]:
    """Yield a Session inside a transaction that always rolls back."""
    engine = get_engine()
    conn = engine.connect()
    tx = conn.begin()
    session = Session(bind=conn)
    try:
        yield session
    finally:
        session.close()
        tx.rollback()
        conn.close()


def test_every_orm_relationship_has_symmetric_back_populates_and_db_fk() -> None:
    """Confirm no Python-only relationships exist without DB FKs and back_populates match."""
    for mapper in Base.registry.mappers:
        table = mapper.local_table
        fk_targets = {fk.referred_table.name for fk in table.foreign_key_constraints}
        for rel in mapper.relationships:
            assert rel.back_populates is not None, (
                f"{mapper.class_.__name__}.{rel.key} is missing back_populates"
            )
            reverse = rel.mapper.relationships.get(rel.back_populates)
            assert reverse is not None, (
                f"Broken back_populates on {mapper.class_.__name__}.{rel.key}"
            )
            assert reverse.back_populates == rel.key

            if rel.direction.name == "MANYTOONE":
                assert rel.mapper.local_table.name in fk_targets, (
                    f"{mapper.class_.__name__}.{rel.key} lacks DB foreign key"
                )


def test_live_postgresql_foreign_keys_match_metadata() -> None:
    engine = get_engine()
    insp = sa_inspect(engine)
    for table_name, table in Base.metadata.tables.items():
        db_fks = insp.get_foreign_keys(table_name)
        db_fk_names = {fk["name"] for fk in db_fks}
        model_fk_names = {fk.name for fk in table.foreign_key_constraints}
        assert db_fk_names == model_fk_names, f"FK mismatch on {table_name}"
        for fk in db_fks:
            assert fk["options"].get("ondelete") == "RESTRICT"

        # Verify every FK column list is covered by a leading index or unique/PK constraint
        indexed_prefixes = [insp.get_pk_constraint(table_name)["constrained_columns"]]
        indexed_prefixes.extend(
            uq["column_names"] for uq in insp.get_unique_constraints(table_name)
        )
        indexed_prefixes.extend(
            idx["column_names"] for idx in insp.get_indexes(table_name)
        )
        for fk in db_fks:
            fk_cols = fk["constrained_columns"]
            assert any(
                pref[: len(fk_cols)] == fk_cols for pref in indexed_prefixes if pref
            ), f"Unindexed FK on {table_name}: {fk['name']} ({fk_cols})"


def test_orm_bidirectional_navigation_and_eager_loading(db_session: Session) -> None:
    """Verify selectinload and joinedload across all domain relationships in PostgreSQL."""
    tenant = Tenant(tenant_code="REL_TEST", name="Relationship Kitchens")
    db_session.add(tenant)
    db_session.flush()

    batch = IngestionBatch(tenant_id=tenant.id, source_name="rel.xlsx", status="done")
    outlet = Outlet(
        tenant_id=tenant.id,
        outlet_code="CK",
        outlet_name="Central Kitchen",
        address="Plot 41, Bommasandra",
        format="Central kitchen + staff canteen",
        outlet_manager="Venkat Rao",
        is_central_kitchen=True,
    )
    bank = BankAccount(
        tenant_id=tenant.id,
        account_name="Main operating account",
        bank_name="HDFC Bank",
        account_type="Current account",
        opening_balance=Decimal("4500000.00"),
    )
    vendor = Vendor(
        tenant_id=tenant.id,
        vendor_code="V001",
        vendor_name="Vendor One",
        category="Dairy",
        status="Active",
        area="Bengaluru",
        credit_days=15,
        contact_person="Ravi",
        phone="99XXXXX111",
        bank_name="SBI",
        account_number_masked="XXXX1234",
    )
    db_session.add_all([batch, outlet, bank, vendor])
    db_session.flush()

    channel = PaymentChannel(
        tenant_id=tenant.id,
        settlement_bank_account_id=bank.id,
        channel_name="UPI / QR collections",
        provider_name="via Paytm for Business",
        channel_type="Payment gateway",
    )
    cash_acct = CashHandlingAccount(
        tenant_id=tenant.id,
        outlet_id=outlet.id,
        account_name="Outlet cash",
        location_scope="Central Kitchen",
    )
    db_session.add_all([channel, cash_acct])
    db_session.flush()

    sale = DailySale(
        tenant_id=tenant.id,
        outlet_id=outlet.id,
        sale_date=date(2026, 9, 1),
        day_of_week="Tue",
        sales_month="Sep-2026",
        channel="Dine-in",
        orders_count=10,
        gross_sales=Decimal("1000.00"),
        discounts=Decimal("0.00"),
        loyalty_redeemed=Decimal("0.00"),
        net_sales=Decimal("1000.00"),
        gst_at_5_percent=Decimal("50.00"),
        total_billed=Decimal("1050.00"),
        cash_amount=Decimal("500.00"),
        upi_amount=Decimal("550.00"),
        card_amount=Decimal("0.00"),
        collected_by_aggregator_on_credit=Decimal("0.00"),
        aggregator_commission=Decimal("0.00"),
        gst_on_commission=Decimal("0.00"),
        penalties=Decimal("0.00"),
    )
    catering = CateringInvoice(
        tenant_id=tenant.id,
        outlet_id=outlet.id,
        invoice_no="CAT-001",
        invoice_date=date(2026, 9, 1),
        event_date=date(2026, 9, 1),
        client_name="Acme",
        billed_by_outlet_label="Central Kitchen",
        pax=50,
        rate_per_plate=Decimal("400.00"),
        gross_amount=Decimal("20000.00"),
        discount_amount=Decimal("0.00"),
        net_amount=Decimal("20000.00"),
        gst_at_5_percent=Decimal("1000.00"),
        invoice_total=Decimal("21000.00"),
        credit_days=30,
        due_date=date(2026, 10, 1),
        amount_received=Decimal("0.00"),
        balance=Decimal("21000.00"),
        status="Not due",
    )
    payout = AggregatorPayout(
        tenant_id=tenant.id,
        outlet_id=outlet.id,
        settlement_id="SWG-1",
        aggregator="Swiggy",
        restaurant_id="412305",
        period_from=date(2026, 9, 1),
        period_to=date(2026, 9, 6),
        orders_count=20,
        net_order_value=Decimal("5000.00"),
        commission=Decimal("1000.00"),
        gst_on_commission_18_percent=Decimal("180.00"),
        penalties=Decimal("0.00"),
        ads_promotions=Decimal("0.00"),
        tds_194_o=Decimal("5.00"),
        payout_expected=Decimal("3815.00"),
        payout_date=date(2026, 9, 9),
        status="Pending",
    )
    pi = PurchaseInvoice(
        tenant_id=tenant.id,
        vendor_id=vendor.id,
        outlet_id=outlet.id,
        vendor_invoice_no="INV-CK-1",
        invoice_date=date(2026, 9, 2),
        vendor_name_as_on_bill="Vendor One",
        bill_to_label="Staff Canteen (CK)",
        category="Dairy",
        description="Milk",
        taxable_value=Decimal("500.00"),
        gst_rate=Decimal("0.0000"),
        cgst=Decimal("0.00"),
        sgst=Decimal("0.00"),
        igst=Decimal("0.00"),
        invoice_total=Decimal("500.00"),
        due_date=date(2026, 9, 17),
        amount_paid=Decimal("0.00"),
        balance_due=Decimal("500.00"),
        payment_status="Unpaid",
    )
    snapshot = VendorPayableSnapshot(
        tenant_id=tenant.id,
        vendor_id=vendor.id,
        ingestion_batch_id=batch.id,
        as_of_date=date(2026, 11, 30),
        vendor_name_snapshot="Vendor One",
        category_snapshot="Dairy",
        credit_days_snapshot=15,
        no_of_bills=1,
        invoiced_amount=Decimal("500.00"),
        paid_amount=Decimal("0.00"),
        outstanding_amount=Decimal("500.00"),
        not_yet_due=Decimal("0.00"),
        overdue_1_30_days=Decimal("0.00"),
        overdue_31_60_days=Decimal("0.00"),
        overdue_61_90_days=Decimal("500.00"),
        overdue_90_plus_days=Decimal("0.00"),
    )
    petty = PettyCashExpense(
        tenant_id=tenant.id,
        outlet_id=outlet.id,
        cash_account_id=cash_acct.id,
        expense_date=date(2026, 9, 2),
        outlet_name_label="Central Kitchen",
        item="Ice",
        amount=Decimal("100.00"),
        bill_available=False,
        paid_by_cashier="Venkat",
    )
    variance = CashUpiVariance(
        tenant_id=tenant.id,
        outlet_id=outlet.id,
        cash_account_id=cash_acct.id,
        payment_channel_id=channel.id,
        variance_date=date(2026, 9, 1),
        outlet_name_label="Central Kitchen",
        cashier="Venkat",
        cash_as_per_pos=Decimal("500.00"),
        upi_as_per_pos=Decimal("550.00"),
        cash_counted_at_closing=Decimal("500.00"),
        upi_as_per_payment_app_report=Decimal("550.00"),
        cash_difference=Decimal("0.00"),
        upi_difference=Decimal("0.00"),
        net_difference=Decimal("0.00"),
    )
    bank_txn = BankStatementTransaction(
        tenant_id=tenant.id,
        bank_account_id=bank.id,
        txn_date=date(2026, 9, 1),
        value_date=date(2026, 9, 1),
        narration="OPENING BALANCE",
        balance=Decimal("4500000.00"),
        is_opening_balance=True,
    )
    db_session.add_all(
        [sale, catering, payout, pi, snapshot, petty, variance, bank_txn]
    )
    db_session.flush()
    db_session.expire_all()

    loaded_tenant = db_session.execute(
        select(Tenant)
        .options(
            selectinload(Tenant.outlets).selectinload(Outlet.daily_sales),
            selectinload(Tenant.outlets).selectinload(Outlet.catering_invoices),
            selectinload(Tenant.outlets).selectinload(Outlet.aggregator_payouts),
            selectinload(Tenant.outlets).selectinload(Outlet.purchase_invoices),
            selectinload(Tenant.outlets).selectinload(Outlet.petty_cash_expenses),
            selectinload(Tenant.outlets).selectinload(Outlet.cash_upi_variances),
            selectinload(Tenant.bank_accounts).selectinload(
                BankAccount.statement_transactions
            ),
            selectinload(Tenant.payment_channels).selectinload(
                PaymentChannel.cash_upi_variances
            ),
            selectinload(Tenant.vendors).selectinload(Vendor.payable_snapshots),
            selectinload(Tenant.ingestion_batches).selectinload(
                IngestionBatch.vendor_payable_snapshots
            ),
        )
        .where(Tenant.id == tenant.id)
    ).scalar_one()

    assert len(loaded_tenant.outlets) == 1
    loaded_outlet = loaded_tenant.outlets[0]
    assert len(loaded_outlet.daily_sales) == 1
    assert len(loaded_outlet.catering_invoices) == 1
    assert len(loaded_outlet.aggregator_payouts) == 1
    assert len(loaded_outlet.purchase_invoices) == 1
    assert len(loaded_outlet.petty_cash_expenses) == 1
    assert len(loaded_outlet.cash_upi_variances) == 1
    assert len(loaded_tenant.bank_accounts[0].statement_transactions) == 1
    assert len(loaded_tenant.payment_channels[0].cash_upi_variances) == 1
    assert len(loaded_tenant.vendors[0].payable_snapshots) == 1
    assert len(loaded_tenant.ingestion_batches[0].vendor_payable_snapshots) == 1

    loaded_variance = db_session.execute(
        select(CashUpiVariance)
        .options(
            joinedload(CashUpiVariance.outlet),
            joinedload(CashUpiVariance.cash_account),
            joinedload(CashUpiVariance.payment_channel).joinedload(
                PaymentChannel.settlement_bank_account
            ),
        )
        .where(CashUpiVariance.id == variance.id)
    ).scalar_one()
    assert loaded_variance.payment_channel is not None
    assert loaded_variance.payment_channel.settlement_bank_account is not None
    assert (
        loaded_variance.payment_channel.settlement_bank_account.account_name
        == "Main operating account"
    )
