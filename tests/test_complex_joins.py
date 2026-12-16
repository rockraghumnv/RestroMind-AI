"""Complex multi-table JOIN, fan-out prevention, EXPLAIN, and integrity tests."""

from __future__ import annotations

from collections.abc import Generator
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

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


def _load_named_queries() -> dict[str, str]:
    raw = SQL_FILE.read_text(encoding="utf-8")
    queries: dict[str, str] = {}
    current_name: str | None = None
    buffer: list[str] = []
    for line in raw.splitlines():
        if line.startswith("-- name:"):
            if current_name and buffer:
                queries[current_name] = "\n".join(buffer).strip().rstrip(";")
            current_name = line.split(":", 1)[1].strip()
            buffer = []
        elif current_name is not None:
            buffer.append(line)
    if current_name and buffer:
        queries[current_name] = "\n".join(buffer).strip().rstrip(";")
    return queries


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


def test_all_analytical_queries_and_fanout_prevention(db_session: Session) -> None:
    """Verify scenarios 1-8 + treasury query on controlled synthetic dataset.

    Synthetic dataset per Phase 6:
    - Outlet BLR01:
      * 3 daily_sales: 1000, 2000, 3000 -> total 6000.00
      * 4 purchase_invoices: 500, 600, 700, 800 -> total 2600.00
      * 2 petty_cash_expenses: 100, 200 -> total 300.00
    Plus CK outlet (linking both Central Kitchen - Bommasandra & Staff Canteen (CK)),
    catering_invoices, aggregator_payouts, vendor_payable_snapshots, cash_upi_variances,
    payment_channels, bank_accounts, and bank_statement_transactions.
    """
    queries = _load_named_queries()
    assert len(queries) == 9

    tenant = Tenant(tenant_code="FANOUT_T", name="Fanout Verification Tenant")
    db_session.add(tenant)
    db_session.flush()

    batch = IngestionBatch(
        tenant_id=tenant.id,
        source_name="synthetic_audit.xlsx",
        status="verified",
    )
    blr01 = Outlet(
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
    )
    ck = Outlet(
        tenant_id=tenant.id,
        outlet_code="CK",
        outlet_name="Central Kitchen",
        address="Plot 41, Bommasandra",
        format="Central kitchen + staff canteen",
        outlet_manager="Venkat Rao",
        is_central_kitchen=True,
    )
    vendor = Vendor(
        tenant_id=tenant.id,
        vendor_code="V001",
        vendor_name="Vendor Alpha",
        category="Groceries",
        status="Active",
        area="Kalasipalya",
        credit_days=15,
        contact_person="Kumar",
        phone="98XXXXX001",
        bank_name="HDFC Bank",
        account_number_masked="XXXX0001",
    )
    bank = BankAccount(
        tenant_id=tenant.id,
        account_name="Main operating account",
        bank_name="HDFC Bank",
        account_number_masked="XXXXXXXX4521",
        ifsc_code="HDFC0XXXXXX",
        account_type="Current account",
        opening_balance=Decimal("4500000.00"),
        opening_balance_date=date(2026, 9, 1),
    )
    db_session.add_all([batch, blr01, ck, vendor, bank])
    db_session.flush()

    upi_channel = PaymentChannel(
        tenant_id=tenant.id,
        settlement_bank_account_id=bank.id,
        channel_name="UPI / QR collections",
        provider_name="via Paytm for Business",
        channel_type="Payment gateway",
    )
    cash_acct = CashHandlingAccount(
        tenant_id=tenant.id,
        outlet_id=blr01.id,
        account_name="Outlet cash",
        location_scope="Koramangala",
    )
    db_session.add_all([upi_channel, cash_acct])
    db_session.flush()

    # 3 Daily Sales for BLR01: 1000, 2000, 3000 -> total 6000
    for idx, (amt, ch) in enumerate(
        [(1000, "Dine-in"), (2000, "Takeaway"), (3000, "Swiggy")], start=1
    ):
        db_session.add(
            DailySale(
                tenant_id=tenant.id,
                outlet_id=blr01.id,
                sale_date=date(2026, 9, idx),
                day_of_week="Tue",
                sales_month="Sep-2026",
                channel=ch,
                orders_count=10,
                gross_sales=Decimal(amt),
                discounts=Decimal("0.00"),
                loyalty_redeemed=Decimal("0.00"),
                net_sales=Decimal(amt),
                gst_at_5_percent=Decimal("0.00"),
                total_billed=Decimal(amt),
                cash_amount=Decimal(amt) if ch != "Swiggy" else Decimal("0.00"),
                upi_amount=Decimal("0.00"),
                card_amount=Decimal("0.00"),
                collected_by_aggregator_on_credit=(
                    Decimal(amt) if ch == "Swiggy" else Decimal("0.00")
                ),
                aggregator_commission=Decimal("0.00"),
                gst_on_commission=Decimal("0.00"),
                penalties=Decimal("0.00"),
            )
        )

    # 4 Purchase Invoices for BLR01: 500, 600, 700, 800 -> total 2600
    # Plus 2 Purchase Invoices for CK (Central Kitchen - Bommasandra & Staff Canteen (CK))
    # Notice two invoices share payment_ref 'BATCH-REF-1' (valid repeated bank ref)
    for idx, amt in enumerate([500, 600, 700, 800], start=1):
        db_session.add(
            PurchaseInvoice(
                tenant_id=tenant.id,
                vendor_id=vendor.id,
                outlet_id=blr01.id,
                vendor_invoice_no=f"PI-BLR-{idx}",
                invoice_date=date(2026, 9, idx),
                vendor_name_as_on_bill="Vendor Alpha",
                bill_to_label="Koramangala",
                category="Groceries",
                description="Item",
                taxable_value=Decimal(amt),
                gst_rate=Decimal("0.0000"),
                cgst=Decimal("0.00"),
                sgst=Decimal("0.00"),
                igst=Decimal("0.00"),
                invoice_total=Decimal(amt),
                due_date=date(2026, 9, 20),
                amount_paid=Decimal(amt) if idx <= 2 else Decimal("0.00"),
                balance_due=Decimal("0.00") if idx <= 2 else Decimal(amt),
                payment_status="Paid" if idx <= 2 else "Unpaid",
                payment_ref="BATCH-REF-1" if idx <= 2 else None,
            )
        )

    db_session.add_all(
        [
            PurchaseInvoice(
                tenant_id=tenant.id,
                vendor_id=vendor.id,
                outlet_id=ck.id,
                vendor_invoice_no="PI-CK-1",
                invoice_date=date(2026, 9, 5),
                vendor_name_as_on_bill="Vendor Alpha",
                bill_to_label="Central Kitchen - Bommasandra",
                category="Groceries",
                description="Bulk staples",
                taxable_value=Decimal("1000.00"),
                gst_rate=Decimal("0.0000"),
                cgst=Decimal("0.00"),
                sgst=Decimal("0.00"),
                igst=Decimal("0.00"),
                invoice_total=Decimal("1000.00"),
                due_date=date(2026, 9, 20),
                amount_paid=Decimal("0.00"),
                balance_due=Decimal("1000.00"),
                payment_status="Unpaid",
            ),
            PurchaseInvoice(
                tenant_id=tenant.id,
                vendor_id=vendor.id,
                outlet_id=ck.id,
                vendor_invoice_no="PI-CK-2",
                invoice_date=date(2026, 9, 6),
                vendor_name_as_on_bill="Vendor Alpha",
                bill_to_label="Staff Canteen (CK)",
                category="Groceries",
                description="Staff lunch",
                taxable_value=Decimal("400.00"),
                gst_rate=Decimal("0.0000"),
                cgst=Decimal("0.00"),
                sgst=Decimal("0.00"),
                igst=Decimal("0.00"),
                invoice_total=Decimal("400.00"),
                due_date=date(2026, 9, 21),
                amount_paid=Decimal("0.00"),
                balance_due=Decimal("400.00"),
                payment_status="Unpaid",
            ),
        ]
    )

    # 2 Petty Cash Expenses for BLR01: 100, 200 -> total 300 (one with NULL cash_account_id)
    db_session.add_all(
        [
            PettyCashExpense(
                tenant_id=tenant.id,
                outlet_id=blr01.id,
                cash_account_id=cash_acct.id,
                expense_date=date(2026, 9, 1),
                outlet_name_label="Koramangala",
                item="Milk",
                paid_to="Booth",
                amount=Decimal("100.00"),
                bill_available=True,
                paid_by_cashier="Lokesh",
            ),
            PettyCashExpense(
                tenant_id=tenant.id,
                outlet_id=blr01.id,
                cash_account_id=None,
                expense_date=date(2026, 9, 2),
                outlet_name_label="Koramangala",
                item="Auto fare",
                paid_to=None,
                amount=Decimal("200.00"),
                bill_available=False,
                paid_by_cashier="Manju",
            ),
        ]
    )

    # Catering invoices (2 rows) & Aggregator payouts (2 rows) for BLR01
    db_session.add_all(
        [
            CateringInvoice(
                tenant_id=tenant.id,
                outlet_id=blr01.id,
                invoice_no="CAT-101",
                invoice_date=date(2026, 9, 10),
                event_date=date(2026, 9, 10),
                client_name="Client A",
                billed_by_outlet_label="Koramangala",
                pax=50,
                rate_per_plate=Decimal("400.00"),
                gross_amount=Decimal("20000.00"),
                discount_amount=Decimal("0.00"),
                net_amount=Decimal("20000.00"),
                gst_at_5_percent=Decimal("1000.00"),
                invoice_total=Decimal("21000.00"),
                credit_days=30,
                due_date=date(2026, 10, 10),
                amount_received=Decimal("21000.00"),
                received_on=date(2026, 9, 25),
                balance=Decimal("0.00"),
                status="Paid",
            ),
            AggregatorPayout(
                tenant_id=tenant.id,
                outlet_id=blr01.id,
                settlement_id="SWG-BLR01-W1",
                aggregator="Swiggy",
                restaurant_id="412305",
                period_from=date(2026, 9, 1),
                period_to=date(2026, 9, 6),
                orders_count=10,
                net_order_value=Decimal("3000.00"),
                commission=Decimal("600.00"),
                gst_on_commission_18_percent=Decimal("108.00"),
                penalties=Decimal("0.00"),
                ads_promotions=Decimal("0.00"),
                tds_194_o=Decimal("3.00"),
                payout_expected=Decimal("2289.00"),
                payout_date=date(2026, 9, 9),
                amount_received=Decimal("2289.00"),
                utr="UTIB99990001",
                difference=Decimal("0.00"),
                status="Reconciled",
            ),
            CashUpiVariance(
                tenant_id=tenant.id,
                outlet_id=blr01.id,
                cash_account_id=cash_acct.id,
                payment_channel_id=None,  # test optional/missing FK
                variance_date=date(2026, 9, 1),
                outlet_name_label="Koramangala",
                cashier="Lokesh",
                cash_as_per_pos=Decimal("1000.00"),
                upi_as_per_pos=Decimal("0.00"),
                cash_counted_at_closing=Decimal("950.00"),
                upi_as_per_payment_app_report=Decimal("0.00"),
                cash_difference=Decimal("-50.00"),
                upi_difference=Decimal("0.00"),
                net_difference=Decimal("-50.00"),
            ),
            VendorPayableSnapshot(
                tenant_id=tenant.id,
                vendor_id=vendor.id,
                ingestion_batch_id=batch.id,
                as_of_date=date(2026, 11, 30),
                vendor_name_snapshot="Vendor Alpha",
                category_snapshot="Groceries",
                credit_days_snapshot=15,
                no_of_bills=6,
                invoiced_amount=Decimal("4000.00"),
                paid_amount=Decimal("1100.00"),
                outstanding_amount=Decimal("2900.00"),
                not_yet_due=Decimal("0.00"),
                overdue_1_30_days=Decimal("0.00"),
                overdue_31_60_days=Decimal("0.00"),
                overdue_61_90_days=Decimal("2900.00"),
                overdue_90_plus_days=Decimal("0.00"),
            ),
            BankStatementTransaction(
                tenant_id=tenant.id,
                bank_account_id=bank.id,
                txn_date=date(2026, 9, 1),
                value_date=date(2026, 9, 1),
                narration="OPENING BALANCE",
                ref_no=None,
                balance=Decimal("4500000.00"),
                is_opening_balance=True,
                line_sequence=1,
            ),
            BankStatementTransaction(
                tenant_id=tenant.id,
                bank_account_id=bank.id,
                txn_date=date(2026, 9, 9),
                value_date=date(2026, 9, 9),
                narration="NEFT CR-SWIGGY LIMITED-UTIB99990001",
                ref_no="NEFTCR0001",
                deposit_cr=Decimal("2289.00"),
                balance=Decimal("4502289.00"),
                is_opening_balance=False,
                line_sequence=2,
            ),
            BankStatementTransaction(
                tenant_id=tenant.id,
                bank_account_id=bank.id,
                txn_date=date(2026, 9, 10),
                value_date=date(2026, 9, 10),
                narration="NEFT DR-VENDOR ALPHA-BATCH",
                ref_no="BATCH-REF-1",
                withdrawal_dr=Decimal("1100.00"),
                balance=Decimal("4501189.00"),
                is_opening_balance=False,
                line_sequence=3,
            ),
        ]
    )
    db_session.flush()

    # Execute and verify every query in sql/analytical_queries.sql
    params = {"tenant_id": tenant.id}

    q1 = db_session.execute(text(queries["q1_tenant_outlet_daily_sales"]), params).mappings().all()
    assert sum(r["total_net_sales"] for r in q1 if r["outlet_code"] == "BLR01") == Decimal("6000.00")

    q2 = db_session.execute(text(queries["q2_tenant_outlet_purchase_vendors"]), params).mappings().all()
    ck_labels = {r["bill_to_label"]: r["total_invoiced"] for r in q2 if r["outlet_code"] == "CK"}
    assert ck_labels == {
        "Central Kitchen - Bommasandra": Decimal("1000.00"),
        "Staff Canteen (CK)": Decimal("400.00"),
    }

    q3 = db_session.execute(text(queries["q3_tenant_vendor_invoices_vs_snapshots"]), params).mappings().one()
    assert q3["live_invoiced"] == Decimal("4000.00")
    assert q3["live_outstanding"] == Decimal("2900.00")
    assert q3["snapshot_outstanding"] == Decimal("2900.00")
    assert q3["reconciliation_diff"] == Decimal("0.00")

    q4 = db_session.execute(text(queries["q4_tenant_outlet_petty_cash"]), params).mappings().all()
    assert sum(r["total_petty_cash"] for r in q4 if r["outlet_code"] == "BLR01") == Decimal("300.00")

    q5 = db_session.execute(text(queries["q5_tenant_outlet_variances_channels"]), params).mappings().one()
    assert q5["payment_channel_name"] is None
    assert q5["total_net_diff"] == Decimal("-50.00")

    q6 = db_session.execute(text(queries["q6_tenant_bank_account_statements"]), params).mappings().one()
    assert q6["operating_txn_count"] == 2
    assert q6["total_deposits_cr"] == Decimal("2289.00")
    assert q6["total_withdrawals_dr"] == Decimal("1100.00")
    assert q6["statement_opening_balance"] == Decimal("4500000.00")

    q7 = db_session.execute(text(queries["q7_tenant_outlet_sales_catering_payouts"]), params).mappings().all()
    blr_q7 = next(r for r in q7 if r["outlet_code"] == "BLR01")
    assert blr_q7["pos_net_sales"] == Decimal("6000.00")
    assert blr_q7["catering_invoiced"] == Decimal("21000.00")
    assert blr_q7["aggregator_payout_expected"] == Decimal("2289.00")

    # CRITICAL PHASE 6 CHECK: q8 comprehensive report must NOT multiply totals!
    q8 = db_session.execute(text(queries["q8_comprehensive_outlet_financial_report"]), params).mappings().all()
    blr_q8 = next(r for r in q8 if r["outlet_code"] == "BLR01")
    assert blr_q8["pos_net_sales"] == Decimal("6000.00")
    assert blr_q8["purchase_invoiced"] == Decimal("2600.00")
    assert blr_q8["petty_cash_total"] == Decimal("300.00")
    assert blr_q8["catering_invoiced"] == Decimal("21000.00")
    assert blr_q8["aggregator_settled_cash"] == Decimal("2289.00")
    assert blr_q8["net_variance_total"] == Decimal("-50.00")

    ck_q8 = next(r for r in q8 if r["outlet_code"] == "CK")
    assert ck_q8["purchase_invoice_count"] == 2
    assert ck_q8["purchase_invoiced"] == Decimal("1400.00")

    q9 = db_session.execute(text(queries["q9_tenant_treasury_bank_summary"]), params).mappings().one()
    assert q9["bank_inflows_cr"] == Decimal("2289.00")
    assert q9["bank_outflows_dr"] == Decimal("1100.00")
    assert q9["snapshot_vendor_outstanding"] == Decimal("2900.00")

    # Verify PostgreSQL EXPLAIN succeeds for all 9 queries
    for q_name, sql in queries.items():
        plan = db_session.execute(text(f"EXPLAIN {sql}"), params).scalars().all()
        assert len(plan) > 0, f"EXPLAIN failed for {q_name}"


def test_duplicate_and_constraint_edge_cases(db_session: Session) -> None:
    """Verify duplicate prevention, snapshot uniqueness, and opening balance rules."""
    tenant = Tenant(tenant_code="EDGE_T", name="Edge Case Tenant")
    db_session.add(tenant)
    db_session.flush()

    outlet = Outlet(
        tenant_id=tenant.id,
        outlet_code="BLR01",
        outlet_name="Koramangala",
        address="Addr",
        format="QSR",
        outlet_manager="Mgr",
    )
    vendor = Vendor(
        tenant_id=tenant.id,
        vendor_code="V001",
        vendor_name="V1",
        category="Dairy",
        status="Active",
        area="BLR",
        credit_days=0,
        contact_person="A",
        phone="99XXXXX111",
        bank_name="SBI",
        account_number_masked="XXXX1",
    )
    bank = BankAccount(
        tenant_id=tenant.id,
        account_name="Main",
        bank_name="HDFC",
        account_type="Current account",
    )
    db_session.add_all([outlet, vendor, bank])
    db_session.flush()

    # Snapshot uniqueness per (tenant_id, vendor_id, as_of_date, source_sheet)
    db_session.add(
        VendorPayableSnapshot(
            tenant_id=tenant.id,
            vendor_id=vendor.id,
            as_of_date=date(2026, 11, 30),
            vendor_name_snapshot="V1",
            category_snapshot="Dairy",
            credit_days_snapshot=0,
            no_of_bills=1,
            invoiced_amount=Decimal("100.00"),
            paid_amount=Decimal("0.00"),
            outstanding_amount=Decimal("100.00"),
            not_yet_due=Decimal("100.00"),
            overdue_1_30_days=Decimal("0.00"),
            overdue_31_60_days=Decimal("0.00"),
            overdue_61_90_days=Decimal("0.00"),
            overdue_90_plus_days=Decimal("0.00"),
        )
    )
    db_session.flush()

    with db_session.begin_nested():
        db_session.add(
            VendorPayableSnapshot(
                tenant_id=tenant.id,
                vendor_id=vendor.id,
                as_of_date=date(2026, 11, 30),
                vendor_name_snapshot="V1",
                category_snapshot="Dairy",
                credit_days_snapshot=0,
                no_of_bills=1,
                invoiced_amount=Decimal("100.00"),
                paid_amount=Decimal("0.00"),
                outstanding_amount=Decimal("100.00"),
                not_yet_due=Decimal("100.00"),
                overdue_1_30_days=Decimal("0.00"),
                overdue_31_60_days=Decimal("0.00"),
                overdue_61_90_days=Decimal("0.00"),
                overdue_90_plus_days=Decimal("0.00"),
            )
        )
        with pytest.raises(IntegrityError):
            db_session.flush()

    # Bank statement rejects both withdrawal_dr and deposit_cr on the same row
    with db_session.begin_nested():
        db_session.add(
            BankStatementTransaction(
                tenant_id=tenant.id,
                bank_account_id=bank.id,
                txn_date=date(2026, 9, 1),
                value_date=date(2026, 9, 1),
                narration="INVALID BOTH SIDES",
                ref_no="BOTH1",
                withdrawal_dr=Decimal("10.00"),
                deposit_cr=Decimal("10.00"),
                balance=Decimal("0.00"),
            )
        )
        with pytest.raises(IntegrityError):
            db_session.flush()
