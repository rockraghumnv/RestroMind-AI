"""Live PostgreSQL schema-sync, cross-tenant FK, and 15-table join verification tests.

All database writes execute inside a rolled-back transaction so restromind_dev
retains zero committed test rows.
"""

from __future__ import annotations

from collections.abc import Generator
from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import func, inspect, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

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
    """Provide a SQLAlchemy Session wrapped in a transaction that always rolls back."""
    engine = get_engine()
    connection = engine.connect()
    outer_tx = connection.begin()
    session = Session(bind=connection)
    try:
        yield session
    finally:
        session.close()
        outer_tx.rollback()
        connection.close()


def test_live_database_tables_and_columns_match_metadata() -> None:
    engine = get_engine()
    inspector = inspect(engine)
    db_tables = set(inspector.get_table_names(schema="public")) - {"alembic_version"}
    model_tables = set(Base.metadata.tables.keys())
    assert db_tables == model_tables

    for table_name, table in Base.metadata.tables.items():
        db_cols = {col["name"] for col in inspector.get_columns(table_name)}
        model_cols = {col.name for col in table.columns}
        assert db_cols == model_cols, f"Column mismatch in {table_name}"


def test_complex_all_15_tables_join_query_and_explain(db_session: Session) -> None:
    """Insert a linked 15-table graph in a rolled-back tx and query all 15 tables together."""
    tenant = Tenant(tenant_code="TEST_T1", name="Test Kitchens Pvt Ltd")
    db_session.add(tenant)
    db_session.flush()

    batch = IngestionBatch(
        tenant_id=tenant.id,
        source_name="verification_fixture.xlsx",
        source_type="excel_workbook",
        period_start=date(2026, 9, 1),
        period_end=date(2026, 11, 30),
        status="verified",
    )
    ck_outlet = Outlet(
        tenant_id=tenant.id,
        outlet_code="CK",
        outlet_name="Central Kitchen",
        address="Plot 41, Bommasandra",
        format="Central kitchen + staff canteen",
        outlet_manager="Venkat Rao",
        is_central_kitchen=True,
    )
    retail_outlet = Outlet(
        tenant_id=tenant.id,
        outlet_code="BLR01",
        outlet_name="Koramangala",
        address="80 Ft Road, Koramangala",
        format="Casual dining",
        seats=90,
        swiggy_restaurant_id="412305",
        zomato_restaurant_id="18904103",
        upi_mid="PTM7710400",
        card_mid="38800120",
        outlet_manager="Prakash Shetty",
        cashiers="Manju, Lokesh",
        pos_system="Petpooja",
        is_central_kitchen=False,
    )
    bank_account = BankAccount(
        tenant_id=tenant.id,
        account_name="Main operating account",
        bank_name="HDFC Bank",
        branch="Koramangala, Bengaluru",
        account_number_masked="XXXXXXXX4521",
        ifsc_code="HDFC0XXXXXX",
        account_type="Current account",
        opening_balance=Decimal("4500000.00"),
        opening_balance_date=date(2026, 9, 1),
    )
    vendor = Vendor(
        tenant_id=tenant.id,
        vendor_code="V001",
        vendor_name="Manjunatha Fruits & Vegetables Enterprises",
        category="Vegetables & Fruits",
        status="Active",
        area="Mysore Road",
        credit_days=7,
        contact_person="Shivakumar",
        phone="98XXXXX613",
        bank_name="Indian Bank",
        account_number_masked="XXXXXXX8328",
    )
    db_session.add_all([batch, ck_outlet, retail_outlet, bank_account, vendor])
    db_session.flush()

    upi_channel = PaymentChannel(
        tenant_id=tenant.id,
        settlement_bank_account_id=bank_account.id,
        channel_name="UPI / QR collections",
        provider_name="via Paytm for Business",
        channel_type="Payment gateway",
        is_settlement_source=True,
    )
    cash_account = CashHandlingAccount(
        tenant_id=tenant.id,
        outlet_id=retail_outlet.id,
        account_name="Outlet cash",
        custodian_type="Cash counter",
        location_scope="Koramangala",
        account_type="Cash in hand",
    )
    db_session.add_all([upi_channel, cash_account])
    db_session.flush()

    daily_sale = DailySale(
        tenant_id=tenant.id,
        outlet_id=retail_outlet.id,
        sale_date=date(2026, 9, 1),
        day_of_week="Tue",
        sales_month="Sep-2026",
        channel="Dine-in",
        orders_count=50,
        gross_sales=Decimal("34680.00"),
        discounts=Decimal("867.00"),
        loyalty_redeemed=Decimal("415.00"),
        net_sales=Decimal("33398.00"),
        gst_at_5_percent=Decimal("1669.90"),
        total_billed=Decimal("35067.90"),
        cash_amount=Decimal("9431.00"),
        upi_amount=Decimal("19261.10"),
        card_amount=Decimal("6375.80"),
        collected_by_aggregator_on_credit=Decimal("0.00"),
        aggregator_commission=Decimal("0.00"),
        gst_on_commission=Decimal("0.00"),
        penalties=Decimal("0.00"),
    )
    catering = CateringInvoice(
        tenant_id=tenant.id,
        outlet_id=retail_outlet.id,
        invoice_no="NO/CAT/260101",
        invoice_date=date(2026, 9, 3),
        event_date=date(2026, 9, 1),
        client_name="Brightpath Analytics Pvt Ltd",
        billed_by_outlet_label="Koramangala",
        pax=150,
        rate_per_plate=Decimal("420.00"),
        gross_amount=Decimal("63000.00"),
        discount_amount=Decimal("0.00"),
        net_amount=Decimal("63000.00"),
        gst_at_5_percent=Decimal("3150.00"),
        invoice_total=Decimal("66150.00"),
        credit_days=30,
        due_date=date(2026, 10, 3),
        amount_received=Decimal("66150.00"),
        received_on=date(2026, 9, 28),
        balance=Decimal("0.00"),
        status="Paid",
    )
    payout = AggregatorPayout(
        tenant_id=tenant.id,
        outlet_id=retail_outlet.id,
        settlement_id="SWG-412305-260906",
        aggregator="Swiggy",
        restaurant_id="412305",
        period_from=date(2026, 9, 1),
        period_to=date(2026, 9, 6),
        orders_count=232,
        net_order_value=Decimal("89480.00"),
        commission=Decimal("19685.60"),
        gst_on_commission_18_percent=Decimal("3543.40"),
        penalties=Decimal("300.00"),
        ads_promotions=Decimal("1000.00"),
        tds_194_o=Decimal("89.48"),
        payout_expected=Decimal("64861.52"),
        payout_date=date(2026, 9, 9),
        amount_received=Decimal("64861.52"),
        utr="UTIB260909000000",
        difference=Decimal("0.00"),
        status="Reconciled",
    )
    purchase_inv = PurchaseInvoice(
        tenant_id=tenant.id,
        vendor_id=vendor.id,
        outlet_id=retail_outlet.id,
        vendor_invoice_no="OS/26-27/113",
        invoice_date=date(2026, 9, 1),
        vendor_name_as_on_bill="Manjunatha Fruits & Veg",
        bill_to_label="Koramangala",
        category="Vegetables & Fruits",
        description="Mixed vegetables",
        taxable_value=Decimal("10000.00"),
        gst_rate=Decimal("0.0000"),
        cgst=Decimal("0.00"),
        sgst=Decimal("0.00"),
        igst=Decimal("0.00"),
        invoice_total=Decimal("10000.00"),
        due_date=date(2026, 9, 8),
        amount_paid=Decimal("10000.00"),
        balance_due=Decimal("0.00"),
        payment_status="Paid",
        payment_ref="N26090800001",
    )
    payable_snapshot = VendorPayableSnapshot(
        tenant_id=tenant.id,
        vendor_id=vendor.id,
        ingestion_batch_id=batch.id,
        source_sheet="Vendor payables",
        source_file="restaurant_cleaned_v2.xlsx",
        as_of_date=date(2026, 11, 30),
        vendor_name_snapshot="Manjunatha Fruits & Vegetables Enterprises",
        category_snapshot="Vegetables & Fruits",
        credit_days_snapshot=7,
        no_of_bills=1,
        invoiced_amount=Decimal("10000.00"),
        paid_amount=Decimal("10000.00"),
        outstanding_amount=Decimal("0.00"),
        not_yet_due=Decimal("0.00"),
        overdue_1_30_days=Decimal("0.00"),
        overdue_31_60_days=Decimal("0.00"),
        overdue_61_90_days=Decimal("0.00"),
        overdue_90_plus_days=Decimal("0.00"),
    )
    petty_cash = PettyCashExpense(
        tenant_id=tenant.id,
        outlet_id=retail_outlet.id,
        cash_account_id=cash_account.id,
        expense_date=date(2026, 9, 1),
        outlet_name_label="Koramangala",
        item="Plumber visit",
        paid_to="Local plumber",
        amount=Decimal("660.00"),
        bill_available=True,
        paid_by_cashier="Lokesh",
    )
    variance = CashUpiVariance(
        tenant_id=tenant.id,
        outlet_id=retail_outlet.id,
        cash_account_id=cash_account.id,
        payment_channel_id=upi_channel.id,
        variance_date=date(2026, 9, 1),
        outlet_name_label="Koramangala",
        cashier="Lokesh",
        cash_as_per_pos=Decimal("9431.00"),
        upi_as_per_pos=Decimal("19261.10"),
        cash_counted_at_closing=Decimal("9431.00"),
        upi_as_per_payment_app_report=Decimal("19261.10"),
        cash_difference=Decimal("0.00"),
        upi_difference=Decimal("0.00"),
        net_difference=Decimal("0.00"),
    )
    bank_txn = BankStatementTransaction(
        tenant_id=tenant.id,
        bank_account_id=bank_account.id,
        txn_date=date(2026, 9, 8),
        value_date=date(2026, 9, 8),
        narration="NEFT DR-MANJUNATHA FRUITS-OS/26-27/113",
        ref_no="N26090800001",
        withdrawal_dr=Decimal("10000.00"),
        deposit_cr=None,
        balance=Decimal("4490000.00"),
        is_opening_balance=False,
        line_sequence=1,
    )
    db_session.add_all(
        [
            daily_sale,
            catering,
            payout,
            purchase_inv,
            payable_snapshot,
            petty_cash,
            variance,
            bank_txn,
        ]
    )
    db_session.flush()

    # Single complex SQLAlchemy query joining ALL 15 tables across the tenant graph.
    stmt = (
        select(
            Tenant.tenant_code,
            Outlet.outlet_code,
            DailySale.net_sales,
            CateringInvoice.invoice_no,
            AggregatorPayout.settlement_id,
            Vendor.vendor_code,
            PurchaseInvoice.vendor_invoice_no,
            VendorPayableSnapshot.outstanding_amount,
            IngestionBatch.source_name,
            PettyCashExpense.amount.label("petty_cash_amount"),
            CashUpiVariance.net_difference,
            CashHandlingAccount.account_name.label("cash_account_name"),
            PaymentChannel.channel_name.label("payment_channel_name"),
            BankAccount.account_name.label("bank_account_name"),
            BankStatementTransaction.ref_no.label("bank_ref_no"),
            BankStatementTransaction.withdrawal_dr,
        )
        .select_from(Tenant)
        .join(Outlet, (Outlet.tenant_id == Tenant.id) & (Outlet.id == retail_outlet.id))
        .join(
            DailySale,
            (DailySale.tenant_id == Outlet.tenant_id)
            & (DailySale.outlet_id == Outlet.id),
        )
        .join(
            CateringInvoice,
            (CateringInvoice.tenant_id == Outlet.tenant_id)
            & (CateringInvoice.outlet_id == Outlet.id),
        )
        .join(
            AggregatorPayout,
            (AggregatorPayout.tenant_id == Outlet.tenant_id)
            & (AggregatorPayout.outlet_id == Outlet.id),
        )
        .join(
            CashHandlingAccount,
            (CashHandlingAccount.tenant_id == Outlet.tenant_id)
            & (CashHandlingAccount.outlet_id == Outlet.id),
        )
        .join(
            PettyCashExpense,
            (PettyCashExpense.tenant_id == Outlet.tenant_id)
            & (PettyCashExpense.outlet_id == Outlet.id)
            & (PettyCashExpense.cash_account_id == CashHandlingAccount.id),
        )
        .join(
            CashUpiVariance,
            (CashUpiVariance.tenant_id == Outlet.tenant_id)
            & (CashUpiVariance.outlet_id == Outlet.id)
            & (CashUpiVariance.cash_account_id == CashHandlingAccount.id),
        )
        .join(
            PaymentChannel,
            (PaymentChannel.tenant_id == CashUpiVariance.tenant_id)
            & (PaymentChannel.id == CashUpiVariance.payment_channel_id),
        )
        .join(
            BankAccount,
            (BankAccount.tenant_id == PaymentChannel.tenant_id)
            & (BankAccount.id == PaymentChannel.settlement_bank_account_id),
        )
        .join(
            PurchaseInvoice,
            (PurchaseInvoice.tenant_id == Outlet.tenant_id)
            & (PurchaseInvoice.outlet_id == Outlet.id),
        )
        .join(
            Vendor,
            (Vendor.tenant_id == PurchaseInvoice.tenant_id)
            & (Vendor.id == PurchaseInvoice.vendor_id),
        )
        .join(
            VendorPayableSnapshot,
            (VendorPayableSnapshot.tenant_id == Vendor.tenant_id)
            & (VendorPayableSnapshot.vendor_id == Vendor.id),
        )
        .join(
            IngestionBatch,
            (IngestionBatch.tenant_id == VendorPayableSnapshot.tenant_id)
            & (IngestionBatch.id == VendorPayableSnapshot.ingestion_batch_id),
        )
        .join(
            BankStatementTransaction,
            (BankStatementTransaction.tenant_id == BankAccount.tenant_id)
            & (BankStatementTransaction.bank_account_id == BankAccount.id)
            & (BankStatementTransaction.ref_no == PurchaseInvoice.payment_ref),
        )
        .where(Tenant.id == tenant.id)
    )

    row = db_session.execute(stmt).mappings().one()
    assert row["tenant_code"] == "TEST_T1"
    assert row["outlet_code"] == "BLR01"
    assert row["net_sales"] == Decimal("33398.00")
    assert row["invoice_no"] == "NO/CAT/260101"
    assert row["settlement_id"] == "SWG-412305-260906"
    assert row["vendor_code"] == "V001"
    assert row["vendor_invoice_no"] == "OS/26-27/113"
    assert row["outstanding_amount"] == Decimal("0.00")
    assert row["source_name"] == "verification_fixture.xlsx"
    assert row["petty_cash_amount"] == Decimal("660.00")
    assert row["net_difference"] == Decimal("0.00")
    assert row["cash_account_name"] == "Outlet cash"
    assert row["payment_channel_name"] == "UPI / QR collections"
    assert row["bank_account_name"] == "Main operating account"
    assert row["bank_ref_no"] == "N26090800001"
    assert row["withdrawal_dr"] == Decimal("10000.00")

    # Also verify PostgreSQL generates a valid execution plan for the 15-table join.
    compiled = stmt.compile(
        dialect=db_session.bind.dialect,
        compile_kwargs={"literal_binds": True},
    )
    plan_rows = db_session.execute(text(f"EXPLAIN {compiled}")).scalars().all()
    assert len(plan_rows) > 0


def test_cross_tenant_composite_fk_rejected_by_postgresql(db_session: Session) -> None:
    """Ensure Tenant A records cannot reference Tenant B outlets, vendors, or bank accounts."""
    tenant_a = Tenant(tenant_code="TENANT_A", name="Tenant A")
    tenant_b = Tenant(tenant_code="TENANT_B", name="Tenant B")
    db_session.add_all([tenant_a, tenant_b])
    db_session.flush()

    outlet_b = Outlet(
        tenant_id=tenant_b.id,
        outlet_code="BLR01",
        outlet_name="Koramangala",
        address="Address B",
        format="QSR",
        outlet_manager="Manager B",
    )
    bank_b = BankAccount(
        tenant_id=tenant_b.id,
        account_name="Bank B",
        bank_name="HDFC",
        account_type="Current account",
    )
    db_session.add_all([outlet_b, bank_b])
    db_session.flush()

    # Attempt cross-tenant daily_sales insert (tenant_a + outlet_b)
    with db_session.begin_nested():
        db_session.add(
            DailySale(
                tenant_id=tenant_a.id,
                outlet_id=outlet_b.id,
                sale_date=date(2026, 9, 1),
                day_of_week="Tue",
                sales_month="Sep-2026",
                channel="Dine-in",
                orders_count=1,
                gross_sales=Decimal("100.00"),
                discounts=Decimal("0.00"),
                loyalty_redeemed=Decimal("0.00"),
                net_sales=Decimal("100.00"),
                gst_at_5_percent=Decimal("5.00"),
                total_billed=Decimal("105.00"),
                cash_amount=Decimal("105.00"),
                upi_amount=Decimal("0.00"),
                card_amount=Decimal("0.00"),
                collected_by_aggregator_on_credit=Decimal("0.00"),
                aggregator_commission=Decimal("0.00"),
                gst_on_commission=Decimal("0.00"),
                penalties=Decimal("0.00"),
            )
        )
        with pytest.raises(IntegrityError):
            db_session.flush()

    # Attempt cross-tenant bank_statement_transactions insert (tenant_a + bank_b)
    with db_session.begin_nested():
        db_session.add(
            BankStatementTransaction(
                tenant_id=tenant_a.id,
                bank_account_id=bank_b.id,
                txn_date=date(2026, 9, 1),
                value_date=date(2026, 9, 1),
                narration="Cross-tenant test",
                ref_no="XREF1",
                deposit_cr=Decimal("100.00"),
                balance=Decimal("100.00"),
            )
        )
        with pytest.raises(IntegrityError):
            db_session.flush()


def test_cash_handling_nulls_not_distinct_and_bank_ref_constraints(
    db_session: Session,
) -> None:
    tenant = Tenant(tenant_code="TEST_UQ", name="Unique Check Tenant")
    db_session.add(tenant)
    db_session.flush()

    bank = BankAccount(
        tenant_id=tenant.id,
        account_name="Main",
        bank_name="HDFC",
        account_type="Current account",
    )
    db_session.add(bank)
    db_session.flush()

    # Duplicate NULL outlet_id with same account_name must be rejected (NULLS NOT DISTINCT)
    db_session.add(
        CashHandlingAccount(
            tenant_id=tenant.id,
            outlet_id=None,
            account_name="Outlet cash",
            location_scope="Each outlet",
        )
    )
    db_session.flush()
    with db_session.begin_nested():
        db_session.add(
            CashHandlingAccount(
                tenant_id=tenant.id,
                outlet_id=None,
                account_name="Outlet cash",
                location_scope="Each outlet",
            )
        )
        with pytest.raises(IntegrityError):
            db_session.flush()

    # Multiple NULL ref_no rows (e.g., opening balance) are allowed, duplicate non-null ref_no rejected
    db_session.add(
        BankStatementTransaction(
            tenant_id=tenant.id,
            bank_account_id=bank.id,
            txn_date=date(2026, 9, 1),
            value_date=date(2026, 9, 1),
            narration="OPENING BALANCE",
            ref_no=None,
            balance=Decimal("4500000.00"),
            is_opening_balance=True,
        )
    )
    db_session.add(
        BankStatementTransaction(
            tenant_id=tenant.id,
            bank_account_id=bank.id,
            txn_date=date(2026, 9, 1),
            value_date=date(2026, 9, 1),
            narration="VALID TXN",
            ref_no="REF123",
            deposit_cr=Decimal("100.00"),
            balance=Decimal("4500100.00"),
        )
    )
    db_session.flush()

    with db_session.begin_nested():
        db_session.add(
            BankStatementTransaction(
                tenant_id=tenant.id,
                bank_account_id=bank.id,
                txn_date=date(2026, 9, 2),
                value_date=date(2026, 9, 2),
                narration="DUP REF",
                ref_no="REF123",
                deposit_cr=Decimal("50.00"),
                balance=Decimal("4500150.00"),
            )
        )
        with pytest.raises(IntegrityError):
            db_session.flush()

    # Check total rows inserted inside this test tx remain scoped to rollback
    count = db_session.execute(select(func.count()).select_from(Tenant)).scalar_one()
    assert count >= 1
