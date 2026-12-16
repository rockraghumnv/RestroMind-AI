"""Comprehensive tests for the RestroMind AI Excel/CSV ingestion pipeline."""

from __future__ import annotations

from collections.abc import Generator
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

import openpyxl
import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from backend.app.database import Base, IngestionBatch, Tenant, get_engine
from backend.app.ingestion import (
    ApprovalRequiredError,
    DuplicateBatchError,
    IngestionConfig,
    IngestionPipeline,
)
from backend.app.ingestion.exceptions import DatabaseIngestionError
from backend.app.ingestion.mapping import normalize_column_header
from backend.app.ingestion.normalizer import (
    looks_like_truncated_narration,
    normalize_outlet_label,
    parse_decimal,
    parse_explicit_date,
)
from backend.app.ingestion.workbook_reader import read_workbook


def _build_synthetic_workbook(
    path: Path,
    *,
    raw_headers: bool = False,
    outlet_alias: str = "Koramangala",
    mixed_date_val: object = datetime(2026, 9, 1),
    duplicate_daily_sale: bool = False,
    bad_summary_total: bool = False,
    truncated_narration: str = "NEFT DR-SRI KRISHNA FRESH -",
) -> Path:
    """Create a self-contained multi-sheet Excel workbook for pipeline tests."""
    wb = openpyxl.Workbook()
    # Remove default sheet
    wb.remove(wb.active)

    def add_sheet(name: str, rows: list[list[object]]) -> None:
        ws = wb.create_sheet(name)
        for r in rows:
            ws.append(r)

    add_sheet("Readme", [["Dummy synthetic workbook"]])
    sales_total = 99999 if bad_summary_total else 3000
    add_sheet(
        "Summary",
        [
            ["Net sales by outlet"],
            ["Outlet", "Sep-2026", "Oct-2026", "Nov-2026", "Total"],
            ["Koramangala", sales_total, 0, 0, sales_total],
            ["Total", sales_total, 0, 0, sales_total],
            ["Net sales by channel"],
            ["Channel", "Sep-2026", "Oct-2026", "Nov-2026", "Total"],
            ["Dine-in", 1000, 0, 0, 1000],
            ["Swiggy", 2000, 0, 0, 2000],
            ["Total", 3000, 0, 0, 3000],
            ["Purchases by location (invoice total incl. GST)"],
            ["Bill to", "Invoices", "Invoice total", "Paid", "Balance due"],
            ["Central Kitchen - Bommasandra", 1, 500, 500, 0],
            ["Staff Canteen (CK)", 1, 600, 0, 600],
            ["Total", 2, 1100, 500, 600],
            ["Open balances as of 30 Nov 2026"],
            ["Item", "Amount"],
            ["Vendor payables outstanding", 600],
            ["Catering receivable", 1050],
            ["Aggregator payouts not yet received", 1500],
            ["Aggregator short receipts", 100],
            ["Bank closing balance", 100400],
        ],
    )
    add_sheet(
        "Outlets",
        [
            [
                "Outlet code" if raw_headers else "outlet_code",
                "Outlet" if raw_headers else "outlet",
                "address",
                "format",
                "seats",
                "swiggy_restaurant_id",
                "zomato_restaurant_id",
                "upi_mid",
                "card_mid",
                "outlet_manager",
                "cashiers",
                "pos",
            ],
            [
                "BLR01",
                "Koramangala",
                "80 Ft Rd",
                "Casual dining",
                90,
                "412305",
                "18904103",
                "PTM7710400",
                "38800120",
                "Prakash",
                "Lokesh",
                "Petpooja",
            ],
            [
                "CK",
                "Central Kitchen",
                "Bommasandra",
                "Central kitchen + staff canteen",
                None,
                None,
                None,
                None,
                None,
                "Venkat",
                None,
                None,
            ],
        ],
    )
    add_sheet(
        "Vendors",
        [
            [
                "vendor_id",
                "vendor_name",
                "category",
                "status",
                "gstin",
                "area",
                "credit_days",
                "contact_person",
                "phone",
                "bank",
                "account_no",
                "onboarded_on",
            ],
            [
                "V001",
                "Alpha Foods Pvt Ltd",
                "Groceries",
                "Active",
                None,
                "Kalasipalya",
                15,
                "Ramesh",
                "98XXXXX111",
                "HDFC",
                "XXXX1111",
                None,
            ],
        ],
    )
    add_sheet(
        "Bank accounts",
        [
            [
                "account",
                "bank",
                "branch",
                "account_no",
                "ifsc",
                "type",
                "used_for",
                "Opening balance 1 Sep 2026"
                if raw_headers
                else "opening_balance_1_sep_2026",
            ],
            [
                "Main operating account",
                "HDFC Bank",
                "Koramangala",
                "XXXX4521",
                "HDFC0XXXXXX",
                "Current account",
                "All collections",
                100000,
            ],
            [
                "UPI / QR collections",
                "via Paytm for Business",
                None,
                None,
                None,
                "Payment gateway",
                "Next day settlement",
                None,
            ],
            [
                "Outlet cash",
                "Cash counter",
                "Each outlet",
                None,
                None,
                "Cash in hand",
                "Petty cash and deposits",
                None,
            ],
        ],
    )
    ds_rows = [
        [
            "date",
            "day",
            "month",
            "outlet_code",
            "outlet",
            "channel",
            "orders",
            "gross_sales",
            "discounts",
            "loyalty_redeemed",
            "net_sales",
            "GST @5%" if raw_headers else "gst_at_5_percent",
            "total_billed",
            "cash",
            "upi",
            "card",
            "Collected by aggregator / on credit"
            if raw_headers
            else "collected_by_aggregator_on_credit",
            "aggregator_commission",
            "gst_on_commission",
            "penalties",
        ],
        [
            datetime(2026, 9, 1),
            "Tue",
            "Sep-2026",
            "BLR01",
            outlet_alias,
            "Dine-in",
            10,
            1000,
            0,
            0,
            1000,
            50,
            1050,
            500,
            550,
            0,
            0,
            0,
            0,
            0,
        ],
        [
            datetime(2026, 9, 1),
            "Tue",
            "Sep-2026",
            "BLR01",
            "Koramangala",
            "Swiggy",
            15,
            2000,
            0,
            0,
            2000,
            100,
            2100,
            0,
            0,
            0,
            2100,
            400,
            72,
            0,
        ],
    ]
    if duplicate_daily_sale:
        ds_rows.append(list(ds_rows[1]))
    add_sheet("Daily sales", ds_rows)

    add_sheet(
        "Catering invoices",
        [
            [
                "invoice_no",
                "invoice_date",
                "event_date",
                "client",
                "billed_by_outlet",
                "pax",
                "rate_per_plate",
                "gross",
                "discount",
                "net",
                "gst_at_5_percent",
                "invoice_total",
                "credit_days",
                "due_date",
                "amount_received",
                "received_on",
                "balance",
                "status",
            ],
            [
                "CAT-001",
                datetime(2026, 9, 5),
                datetime(2026, 9, 5),
                "Corp Client",
                "Koramangala",
                10,
                100,
                1000,
                0,
                1000,
                50,
                1050,
                30,
                datetime(2026, 10, 5),
                0,
                None,
                1050,
                "Not due",
            ],
        ],
    )
    add_sheet(
        "Aggregator payouts",
        [
            [
                "settlement_id",
                "aggregator",
                "restaurant_id",
                "period_from",
                "period_to",
                "orders",
                "net_order_value",
                "commission",
                "gst_on_commission_18_percent",
                "penalties",
                "ads_promotions",
                "TDS 194-O" if raw_headers else "tds_194_o",
                "payout_expected",
                "payout_date",
                "amount_received",
                "utr",
                "difference",
                "status",
                "remarks",
            ],
            [
                "SWG-1",
                "Swiggy",
                412305,
                datetime(2026, 9, 1),
                datetime(2026, 9, 6),
                15,
                2000,
                400,
                72,
                0,
                0,
                2,
                1526,
                datetime(2026, 9, 9),
                1426,
                "UTIB123",
                -100,
                "Short received",
                "Ticket raised",
            ],
            [
                "SWG-2",
                "Swiggy",
                "412305",
                datetime(2026, 9, 7),
                datetime(2026, 9, 13),
                10,
                1900,
                340,
                58,
                0,
                0,
                2,
                1500,
                datetime(2026, 9, 16),
                None,
                None,
                None,
                "Not received",
                None,
            ],
        ],
    )
    add_sheet(
        "Purchase invoices",
        [
            [
                "vendor_invoice_no",
                "invoice_date",
                "vendor_id",
                "vendor_name_as_on_bill",
                "vendor_gstin",
                "bill_to",
                "category",
                "description",
                "taxable_value",
                "gst_rate",
                "cgst",
                "sgst",
                "igst",
                "invoice_total",
                "due_date",
                "amount_paid",
                "balance_due",
                "payment_status",
                "payment_ref",
            ],
            [
                "PI-1",
                mixed_date_val,
                "V001",
                "Alpha Foods",  # deliberate slight variation from master
                None,
                "Central Kitchen - Bommasandra",
                "Groceries",
                "Rice",
                500,
                0,
                0,
                0,
                0,
                500,
                datetime(2026, 9, 16),
                500,
                0,
                "Paid",
                "NEFT001",
            ],
            [
                "PI-2",
                "04 Sep 2026",
                "V001",
                "Alpha Foods Pvt Ltd",
                None,
                "Staff Canteen (CK)",
                "Groceries",
                "Oil",
                600,
                0,
                0,
                0,
                0,
                600,
                datetime(2026, 9, 19),
                0,
                600,
                "Unpaid",
                None,
            ],
        ],
    )
    if raw_headers:
        add_sheet(
            "Vendor payables",
            [
                ["As of", datetime(2026, 11, 30)],
                [],
                [
                    "Vendor ID",
                    "Vendor name",
                    "Category",
                    "Credit days",
                    "No. of bills",
                    "Invoiced",
                    "Paid",
                    "Outstanding",
                    "Not yet due",
                    "Overdue 1-30 days",
                    "Overdue 31-60 days",
                    "Overdue 61-90 days",
                    "Overdue 90+ days",
                ],
                ["V001", "Alpha Foods Pvt Ltd", "Groceries", 15, 2, 1100, 500, 600, 0, 0, 0, 600, 0],
                ["Total", None, None, None, 2, 1100, 500, 600, 0, 0, 0, 600, 0],
            ],
        )
    else:
        add_sheet(
            "Vendor payables",
            [
                [
                    "as_of_date",
                    "vendor_id",
                    "vendor_name",
                    "category",
                    "credit_days",
                    "no_of_bills",
                    "invoiced",
                    "paid",
                    "outstanding",
                    "not_yet_due",
                    "overdue_1_30_days",
                    "overdue_31_60_days",
                    "overdue_61_90_days",
                    "overdue_90_days",
                ],
                [datetime(2026, 11, 30), "V001", "Alpha Foods Pvt Ltd", "Groceries", 15, 2, 1100, 500, 600, 0, 0, 0, 600, 0],
            ],
        )
    add_sheet(
        "Petty cash",
        [
            ["date", "outlet_code", "outlet", "item", "paid_to", "amount", "bill_available", "paid_by_cashier"],
            [datetime(2026, 9, 1), "BLR01", outlet_alias, "Milk", None, 100, "No", "Lokesh"],
        ],
    )
    add_sheet(
        "Cash-UPI variance",
        [
            [
                "date",
                "outlet",
                "cashier",
                "cash_as_per_pos",
                "upi_as_per_pos",
                "cash_counted_at_closing",
                "upi_as_per_payment_app_report",
                "cash_difference",
                "upi_difference",
                "net_difference",
                "cashier_remarks",
            ],
            [datetime(2026, 9, 1), outlet_alias, "Lokesh", 500, 550, 500, 550, 0, 0, 0, None],
        ],
    )
    add_sheet(
        "Bank statement",
        [
            ["txn_date", "value_date", "narration", "ref_no", "withdrawal_dr", "deposit_cr", "balance"],
            [datetime(2026, 9, 1), datetime(2026, 9, 1), "OPENING BALANCE", None, None, None, 100000],
            [datetime(2026, 9, 5), datetime(2026, 9, 5), truncated_narration, "NEFT001", 500, None, 99500],
            [datetime(2026, 9, 9), datetime(2026, 9, 9), "NEFT CR-SWIGGY LIMITED-UTIB123", "NEFTCR1", None, 900, 100400],
        ],
    )
    wb.save(path)
    return path


@pytest.fixture()
def savepoint_session_factory() -> Generator[sessionmaker[Session], None, None]:
    """Provide a sessionmaker bound to a rolled-back outer PostgreSQL transaction."""
    engine = get_engine()
    conn = engine.connect()
    outer_tx = conn.begin()
    factory = sessionmaker(
        bind=conn,
        autoflush=False,
        autocommit=False,
        expire_on_commit=False,
        join_transaction_mode="create_savepoint",
    )
    try:
        yield factory
    finally:
        outer_tx.rollback()
        conn.close()


def test_column_mapping_and_alias_normalization() -> None:
    assert normalize_column_header("GST @5%") == "gst_at_5_percent"
    assert normalize_column_header("TDS 194-O") == "tds_194_o"
    assert normalize_column_header("Paid by (cashier)") == "paid_by_cashier"
    assert normalize_outlet_label("Indira Nagar") == ("Indiranagar", True)
    assert normalize_outlet_label("Kormangala") == ("Koramangala", True)
    assert normalize_outlet_label("Malleswaram") == ("Malleshwaram", True)
    assert normalize_outlet_label("Unknown Bistro") == ("Unknown Bistro", False)


def test_missing_values_and_date_ambiguity_handling() -> None:
    # NULL vs zero vs empty string vs non-numeric
    assert parse_decimal(None) == (None, None)
    assert parse_decimal("   ") == (None, None)
    assert parse_decimal(0) == (Decimal("0.00"), None)
    assert parse_decimal("abc")[1] is not None

    # Mixed explicit date formats
    assert parse_explicit_date("04 Sep 2026", date_order="STRICT").value == date(2026, 9, 4)
    assert parse_explicit_date("02/09/26", date_order="DMY").value == date(2026, 9, 2)
    ambig = parse_explicit_date("02/09/26", date_order="STRICT")
    assert ambig.status == "ambiguous"
    assert ambig.value is None
    bad = parse_explicit_date("not-a-date", date_order="DMY")
    assert bad.status == "unparseable"


def test_truncated_bank_narration_preserved_verbatim() -> None:
    narr = "NEFT DR-SRI KRISHNA FRESH -"
    assert looks_like_truncated_narration(narr) is True


def test_raw_header_workbook_parsing_and_dry_run(tmp_path: Path) -> None:
    wb_path = _build_synthetic_workbook(
        tmp_path / "raw_like.xlsx",
        raw_headers=True,
        outlet_alias="Kormangala",
        mixed_date_val="01-09-2026",
    )
    payload = read_workbook(wb_path)
    assert len(payload.sheets["Vendor payables"].rows) == 1
    assert len(payload.sheets["Vendor payables"].dropped_presentation_rows) == 1

    pipeline = IngestionPipeline()
    report = pipeline.run(
        IngestionConfig(
            file_path=wb_path,
            tenant_code="SYNTH_RAW",
            tenant_name="Synthetic Raw",
            mode="dry_run",
            write_reports=False,
        )
    )
    assert report.status == "dry_run_passed"
    assert report.reconciliation_passed is True
    assert report.totals["rejected_rows"] == 0
    assert report.normalization["outlet_alias_normalization_count"] >= 1
    assert report.normalization["truncated_narration_count"] == 1


def test_ambiguous_name_and_duplicate_rows_rejected(tmp_path: Path) -> None:
    wb_path = _build_synthetic_workbook(
        tmp_path / "bad_rows.xlsx",
        outlet_alias="Mystery Outlet",
        mixed_date_val="02/09/26",
        duplicate_daily_sale=True,
    )
    pipeline = IngestionPipeline()
    report = pipeline.run(
        IngestionConfig(
            file_path=wb_path,
            tenant_code="SYNTH_BAD",
            tenant_name="Bad Rows",
            mode="dry_run",
            date_order="STRICT",
            write_reports=False,
        )
    )
    assert report.status == "dry_run_issues"
    assert report.totals["rejected_rows"] >= 4
    assert report.resolution["unresolved_reference_count"] >= 3
    # To test duplicate business key separately from unknown outlet, build a valid workbook with dup row
    dup_wb = _build_synthetic_workbook(
        tmp_path / "dup_only.xlsx",
        duplicate_daily_sale=True,
    )
    dup_report = pipeline.run(
        IngestionConfig(
            file_path=dup_wb,
            tenant_code="SYNTH_DUP",
            tenant_name="Dup Rows",
            mode="dry_run",
            write_reports=False,
        )
    )
    assert len(dup_report.duplicates) == 1
    assert dup_report.totals["rejected_rows"] == 1


def test_reconciliation_failure_and_approval_gate(tmp_path: Path) -> None:
    wb_path = _build_synthetic_workbook(tmp_path / "good.xlsx")
    pipeline = IngestionPipeline()
    with pytest.raises(ApprovalRequiredError):
        pipeline.run(
            IngestionConfig(
                file_path=wb_path,
                tenant_code="T1",
                tenant_name="T1",
                mode="import",
                approved=False,
                write_reports=False,
            )
        )

    bad_recon_path = _build_synthetic_workbook(tmp_path / "bad_recon.xlsx", bad_summary_total=True)
    report = pipeline.run(
        IngestionConfig(
            file_path=bad_recon_path,
            tenant_code="T1",
            tenant_name="T1",
            mode="dry_run",
            write_reports=False,
        )
    )
    assert report.reconciliation_passed is False


def test_import_idempotency_tenant_isolation_and_rollback(
    tmp_path: Path, savepoint_session_factory: sessionmaker[Session]
) -> None:
    wb_path = _build_synthetic_workbook(tmp_path / "import_test.xlsx")
    pipeline = IngestionPipeline(session_factory=savepoint_session_factory)

    # 1. Approved import succeeds and reconciles from PostgreSQL
    res1 = pipeline.run(
        IngestionConfig(
            file_path=wb_path,
            tenant_code="PIPE_T1",
            tenant_name="Pipeline Tenant 1",
            mode="import",
            approved=True,
            write_reports=False,
        )
    )
    assert res1.status == "completed"
    assert res1.database_load is not None
    assert res1.database_load["db_total_counts"]["daily_sales"] == 2
    assert res1.database_load["db_total_counts"]["purchase_invoices"] == 2

    # 2. Re-importing same file hash for same tenant triggers DuplicateBatchError
    with pytest.raises(DuplicateBatchError):
        pipeline.run(
            IngestionConfig(
                file_path=wb_path,
                tenant_code="PIPE_T1",
                tenant_name="Pipeline Tenant 1",
                mode="import",
                approved=True,
                on_duplicate="error",
                write_reports=False,
            )
        )

    # 3. on_duplicate="skip" skips cleanly without creating duplicate rows
    res_skip = pipeline.run(
        IngestionConfig(
            file_path=wb_path,
            tenant_code="PIPE_T1",
            tenant_name="Pipeline Tenant 1",
            mode="import",
            approved=True,
            on_duplicate="skip",
            write_reports=False,
        )
    )
    assert res_skip.status == "skipped_duplicate"

    # 4. Different tenant CAN import the same file independently (multi-tenant isolation)
    res_t2 = pipeline.run(
        IngestionConfig(
            file_path=wb_path,
            tenant_code="PIPE_T2",
            tenant_name="Pipeline Tenant 2",
            mode="import",
            approved=True,
            write_reports=False,
        )
    )
    assert res_t2.status == "completed"

    # 5. Simulated DB failure rolls back business data and preserves failed batch record
    # Build a valid workbook with a different SHA-256 hash that collides with already-imported
    # PIPE_T1 records in PostgreSQL (e.g., duplicate DailySale/CateringInvoice unique key).
    bad_wb = _build_synthetic_workbook(
        tmp_path / "dup_in_db.xlsx",
        truncated_narration="NEFT DR-DIFFERENT HASH TEST -",
    )

    with pytest.raises(DatabaseIngestionError):
        pipeline.run(
            IngestionConfig(
                file_path=bad_wb,
                tenant_code="PIPE_T1",
                tenant_name="Pipeline Tenant 1",
                mode="import",
                approved=True,
                write_reports=False,
            )
        )

    with savepoint_session_factory() as check_sess:
        t1 = check_sess.execute(
            select(Tenant).where(Tenant.tenant_code == "PIPE_T1")
        ).scalar_one()
        batches = check_sess.execute(
            select(IngestionBatch).where(IngestionBatch.tenant_id == t1.id)
        ).scalars().all()
        statuses = sorted(b.status for b in batches)
        assert statuses == ["completed", "failed"]
        # Business row counts for PIPE_T1 remain untouched after rollback
        from backend.app.database import DailySale

        ds_cnt = check_sess.execute(
            select(func.count()).select_from(DailySale).where(DailySale.tenant_id == t1.id)
        ).scalar_one()
        assert ds_cnt == 2
