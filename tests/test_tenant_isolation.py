"""Multi-tenant isolation tests for composite FKs, queries, and ORM relationships."""

from __future__ import annotations

from collections.abc import Generator
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from backend.app.database import (
    AggregatorPayout,
    BankAccount,
    BankStatementTransaction,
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

SQL_FILE = Path(__file__).resolve().parent.parent / "sql" / "analytical_queries.sql"


@pytest.fixture()
def db_session() -> Generator[Session, None, None]:
    """Yield a Session wrapped in a transaction that always rolls back."""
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


def _create_tenant_graph(
    session: Session, code: str, outlet_code: str, amount: Decimal
) -> dict[str, object]:
    tenant = Tenant(tenant_code=code, name=f"Org {code}")
    session.add(tenant)
    session.flush()

    outlet = Outlet(
        tenant_id=tenant.id,
        outlet_code=outlet_code,
        outlet_name=f"Outlet {code}",
        address=f"Addr {code}",
        format="QSR",
        outlet_manager=f"Mgr {code}",
    )
    vendor = Vendor(
        tenant_id=tenant.id,
        vendor_code="V001",
        vendor_name=f"Vendor {code}",
        category="Dairy",
        status="Active",
        area="Bengaluru",
        credit_days=15,
        contact_person="Rep",
        phone="99XXXXX000",
        bank_name="HDFC",
        account_number_masked="XXXX1",
    )
    bank = BankAccount(
        tenant_id=tenant.id,
        account_name="Main operating account",
        bank_name="HDFC Bank",
        account_type="Current account",
    )
    batch = IngestionBatch(tenant_id=tenant.id, source_name=f"{code}.xlsx")
    session.add_all([outlet, vendor, bank, batch])
    session.flush()

    channel = PaymentChannel(
        tenant_id=tenant.id,
        settlement_bank_account_id=bank.id,
        channel_name="UPI / QR collections",
        provider_name="Paytm",
        channel_type="Payment gateway",
    )
    cash_acct = CashHandlingAccount(
        tenant_id=tenant.id,
        outlet_id=outlet.id,
        account_name="Outlet cash",
        location_scope=outlet.outlet_name,
    )
    session.add_all([channel, cash_acct])
    session.flush()

    session.add_all(
        [
            DailySale(
                tenant_id=tenant.id,
                outlet_id=outlet.id,
                sale_date=date(2026, 9, 1),
                day_of_week="Tue",
                sales_month="Sep-2026",
                channel="Dine-in",
                orders_count=5,
                gross_sales=amount,
                discounts=Decimal("0.00"),
                loyalty_redeemed=Decimal("0.00"),
                net_sales=amount,
                gst_at_5_percent=Decimal("0.00"),
                total_billed=amount,
                cash_amount=amount,
                upi_amount=Decimal("0.00"),
                card_amount=Decimal("0.00"),
                collected_by_aggregator_on_credit=Decimal("0.00"),
                aggregator_commission=Decimal("0.00"),
                gst_on_commission=Decimal("0.00"),
                penalties=Decimal("0.00"),
            ),
            PurchaseInvoice(
                tenant_id=tenant.id,
                vendor_id=vendor.id,
                outlet_id=outlet.id,
                vendor_invoice_no="INV-1",
                invoice_date=date(2026, 9, 1),
                vendor_name_as_on_bill=vendor.vendor_name,
                bill_to_label=outlet.outlet_name,
                category="Dairy",
                description="Milk",
                taxable_value=Decimal("100.00"),
                gst_rate=Decimal("0.0000"),
                cgst=Decimal("0.00"),
                sgst=Decimal("0.00"),
                igst=Decimal("0.00"),
                invoice_total=Decimal("100.00"),
                due_date=date(2026, 9, 16),
                amount_paid=Decimal("0.00"),
                balance_due=Decimal("100.00"),
                payment_status="Unpaid",
            ),
            BankStatementTransaction(
                tenant_id=tenant.id,
                bank_account_id=bank.id,
                txn_date=date(2026, 9, 1),
                value_date=date(2026, 9, 1),
                narration="OPENING",
                balance=amount,
                is_opening_balance=True,
            ),
        ]
    )
    session.flush()
    return {
        "tenant": tenant,
        "outlet": outlet,
        "vendor": vendor,
        "bank": bank,
        "batch": batch,
        "channel": channel,
        "cash_acct": cash_acct,
    }


def test_composite_foreign_keys_block_all_cross_tenant_references(
    db_session: Session,
) -> None:
    """Every tenant-owned child table rejects cross-tenant parent UUIDs at DB level."""
    a = _create_tenant_graph(db_session, "TA", "BLR01", Decimal("1111.00"))
    b = _create_tenant_graph(db_session, "TB", "BLR01", Decimal("9999.00"))

    ta: Tenant = a["tenant"]  # type: ignore[assignment]
    ob: Outlet = b["outlet"]  # type: ignore[assignment]
    vb: Vendor = b["vendor"]  # type: ignore[assignment]
    bb: BankAccount = b["bank"]  # type: ignore[assignment]
    bat_b: IngestionBatch = b["batch"]  # type: ignore[assignment]
    ch_b: PaymentChannel = b["channel"]  # type: ignore[assignment]
    ca_b: CashHandlingAccount = b["cash_acct"]  # type: ignore[assignment]
    oa: Outlet = a["outlet"]  # type: ignore[assignment]
    va: Vendor = a["vendor"]  # type: ignore[assignment]

    cross_tenant_cases = [
        PaymentChannel(
            tenant_id=ta.id,
            settlement_bank_account_id=bb.id,
            channel_name="X-Channel",
            provider_name="Paytm",
            channel_type="Payment gateway",
        ),
        CashHandlingAccount(
            tenant_id=ta.id,
            outlet_id=ob.id,
            account_name="X-Cash",
            location_scope="X",
        ),
        DailySale(
            tenant_id=ta.id,
            outlet_id=ob.id,
            sale_date=date(2026, 9, 2),
            day_of_week="Wed",
            sales_month="Sep-2026",
            channel="Dine-in",
            orders_count=1,
            gross_sales=Decimal("10.00"),
            discounts=Decimal("0.00"),
            loyalty_redeemed=Decimal("0.00"),
            net_sales=Decimal("10.00"),
            gst_at_5_percent=Decimal("0.00"),
            total_billed=Decimal("10.00"),
            cash_amount=Decimal("10.00"),
            upi_amount=Decimal("0.00"),
            card_amount=Decimal("0.00"),
            collected_by_aggregator_on_credit=Decimal("0.00"),
            aggregator_commission=Decimal("0.00"),
            gst_on_commission=Decimal("0.00"),
            penalties=Decimal("0.00"),
        ),
        CateringInvoice(
            tenant_id=ta.id,
            outlet_id=ob.id,
            invoice_no="X-CAT",
            invoice_date=date(2026, 9, 2),
            event_date=date(2026, 9, 2),
            client_name="X",
            billed_by_outlet_label="X",
            pax=10,
            rate_per_plate=Decimal("100.00"),
            gross_amount=Decimal("1000.00"),
            discount_amount=Decimal("0.00"),
            net_amount=Decimal("1000.00"),
            gst_at_5_percent=Decimal("50.00"),
            invoice_total=Decimal("1050.00"),
            credit_days=15,
            due_date=date(2026, 9, 17),
            amount_received=Decimal("0.00"),
            balance=Decimal("1050.00"),
            status="Not due",
        ),
        AggregatorPayout(
            tenant_id=ta.id,
            outlet_id=ob.id,
            settlement_id="X-SWG",
            aggregator="Swiggy",
            restaurant_id="999",
            period_from=date(2026, 9, 1),
            period_to=date(2026, 9, 6),
            orders_count=1,
            net_order_value=Decimal("100.00"),
            commission=Decimal("20.00"),
            gst_on_commission_18_percent=Decimal("3.60"),
            penalties=Decimal("0.00"),
            ads_promotions=Decimal("0.00"),
            tds_194_o=Decimal("0.10"),
            payout_expected=Decimal("76.30"),
            payout_date=date(2026, 9, 9),
            status="Pending",
        ),
        PurchaseInvoice(
            tenant_id=ta.id,
            vendor_id=vb.id,
            outlet_id=oa.id,
            vendor_invoice_no="X-PI-V",
            invoice_date=date(2026, 9, 2),
            vendor_name_as_on_bill="X",
            bill_to_label="X",
            category="Dairy",
            description="X",
            taxable_value=Decimal("10.00"),
            gst_rate=Decimal("0.0000"),
            cgst=Decimal("0.00"),
            sgst=Decimal("0.00"),
            igst=Decimal("0.00"),
            invoice_total=Decimal("10.00"),
            due_date=date(2026, 9, 2),
            amount_paid=Decimal("0.00"),
            balance_due=Decimal("10.00"),
            payment_status="Unpaid",
        ),
        PurchaseInvoice(
            tenant_id=ta.id,
            vendor_id=va.id,
            outlet_id=ob.id,
            vendor_invoice_no="X-PI-O",
            invoice_date=date(2026, 9, 2),
            vendor_name_as_on_bill="X",
            bill_to_label="X",
            category="Dairy",
            description="X",
            taxable_value=Decimal("10.00"),
            gst_rate=Decimal("0.0000"),
            cgst=Decimal("0.00"),
            sgst=Decimal("0.00"),
            igst=Decimal("0.00"),
            invoice_total=Decimal("10.00"),
            due_date=date(2026, 9, 2),
            amount_paid=Decimal("0.00"),
            balance_due=Decimal("10.00"),
            payment_status="Unpaid",
        ),
        VendorPayableSnapshot(
            tenant_id=ta.id,
            vendor_id=vb.id,
            ingestion_batch_id=None,
            as_of_date=date(2026, 11, 30),
            vendor_name_snapshot="X",
            category_snapshot="Dairy",
            credit_days_snapshot=0,
            no_of_bills=1,
            invoiced_amount=Decimal("10.00"),
            paid_amount=Decimal("0.00"),
            outstanding_amount=Decimal("10.00"),
            not_yet_due=Decimal("10.00"),
            overdue_1_30_days=Decimal("0.00"),
            overdue_31_60_days=Decimal("0.00"),
            overdue_61_90_days=Decimal("0.00"),
            overdue_90_plus_days=Decimal("0.00"),
        ),
        VendorPayableSnapshot(
            tenant_id=ta.id,
            vendor_id=va.id,
            ingestion_batch_id=bat_b.id,
            as_of_date=date(2026, 11, 30),
            vendor_name_snapshot="X",
            category_snapshot="Dairy",
            credit_days_snapshot=0,
            no_of_bills=1,
            invoiced_amount=Decimal("10.00"),
            paid_amount=Decimal("0.00"),
            outstanding_amount=Decimal("10.00"),
            not_yet_due=Decimal("10.00"),
            overdue_1_30_days=Decimal("0.00"),
            overdue_31_60_days=Decimal("0.00"),
            overdue_61_90_days=Decimal("0.00"),
            overdue_90_plus_days=Decimal("0.00"),
        ),
        PettyCashExpense(
            tenant_id=ta.id,
            outlet_id=ob.id,
            expense_date=date(2026, 9, 2),
            outlet_name_label="X",
            item="X",
            amount=Decimal("10.00"),
            bill_available=False,
            paid_by_cashier="X",
        ),
        PettyCashExpense(
            tenant_id=ta.id,
            outlet_id=oa.id,
            cash_account_id=ca_b.id,
            expense_date=date(2026, 9, 2),
            outlet_name_label="X",
            item="X",
            amount=Decimal("10.00"),
            bill_available=False,
            paid_by_cashier="X",
        ),
        CashUpiVariance(
            tenant_id=ta.id,
            outlet_id=oa.id,
            payment_channel_id=ch_b.id,
            variance_date=date(2026, 9, 2),
            outlet_name_label="X",
            cashier="X",
            cash_as_per_pos=Decimal("0.00"),
            upi_as_per_pos=Decimal("0.00"),
            cash_counted_at_closing=Decimal("0.00"),
            upi_as_per_payment_app_report=Decimal("0.00"),
            cash_difference=Decimal("0.00"),
            upi_difference=Decimal("0.00"),
            net_difference=Decimal("0.00"),
        ),
        BankStatementTransaction(
            tenant_id=ta.id,
            bank_account_id=bb.id,
            txn_date=date(2026, 9, 2),
            value_date=date(2026, 9, 2),
            narration="X",
            ref_no="X-REF",
            deposit_cr=Decimal("10.00"),
            balance=Decimal("10.00"),
        ),
    ]

    for bad_row in cross_tenant_cases:
        with db_session.begin_nested():
            db_session.add(bad_row)
            with pytest.raises(IntegrityError):
                db_session.flush()


def test_analytical_queries_and_orm_strictly_scope_by_tenant(
    db_session: Session,
) -> None:
    """Analytical queries and ORM relationships for Tenant A never leak Tenant B."""
    a = _create_tenant_graph(db_session, "TA_ISO", "BLR01", Decimal("1234.00"))
    b = _create_tenant_graph(db_session, "TB_ISO", "BLR01", Decimal("8888.00"))

    ta: Tenant = a["tenant"]  # type: ignore[assignment]
    tb: Tenant = b["tenant"]  # type: ignore[assignment]

    # Both tenants can use identical business codes ('BLR01', 'V001', 'INV-1') independently
    loaded_a = db_session.execute(
        select(Tenant)
        .options(selectinload(Tenant.outlets).selectinload(Outlet.daily_sales))
        .where(Tenant.id == ta.id)
    ).scalar_one()
    assert len(loaded_a.outlets) == 1
    assert loaded_a.outlets[0].daily_sales[0].net_sales == Decimal("1234.00")

    # Run q8 comprehensive query for Tenant A and Tenant B separately
    raw = SQL_FILE.read_text(encoding="utf-8")
    q8_sql = raw.split("-- name: q8_comprehensive_outlet_financial_report", 1)[1]
    q8_sql = q8_sql.split("-- name:", 1)[0].strip().rstrip(";")

    res_a = db_session.execute(text(q8_sql), {"tenant_id": ta.id}).mappings().one()
    res_b = db_session.execute(text(q8_sql), {"tenant_id": tb.id}).mappings().one()

    assert res_a["tenant_code"] == "TA_ISO"
    assert res_a["pos_net_sales"] == Decimal("1234.00")
    assert res_b["tenant_code"] == "TB_ISO"
    assert res_b["pos_net_sales"] == Decimal("8888.00")
