"""Dependency-aware, transactional PostgreSQL loader with idempotency safeguards."""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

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
)

from .exceptions import DatabaseIngestionError, DuplicateBatchError
from .reconciler import ReconciliationCheck, SummaryControlTargets, reconcile_from_database


@dataclass
class LoadResult:
    """Result of transactional PostgreSQL ingestion and post-import verification."""

    batch_id: uuid.UUID
    tenant_id: uuid.UUID
    status: str  # "completed", "skipped_duplicate"
    inserted_counts: dict[str, int] = field(default_factory=dict)
    db_total_counts: dict[str, int] = field(default_factory=dict)
    post_import_reconciliation: list[ReconciliationCheck] = field(default_factory=list)


def _find_completed_batch_by_hash(
    session: Session,
    tenant_id: uuid.UUID,
    file_hash: str,
    idempotency_key: str | None = None,
) -> IngestionBatch | None:
    batches = session.execute(
        select(IngestionBatch).where(
            IngestionBatch.tenant_id == tenant_id,
            IngestionBatch.status == "completed",
        )
    ).scalars().all()
    for batch in batches:
        if not batch.notes:
            continue
        try:
            meta = json.loads(batch.notes)
        except json.JSONDecodeError:
            continue
        if meta.get("source_file_hash") == file_hash:
            return batch
        if idempotency_key and meta.get("idempotency_key") == idempotency_key:
            return batch
    return None


def _record_failed_batch(
    session_factory: sessionmaker[Session],
    *,
    batch_id: uuid.UUID,
    tenant_code: str,
    tenant_name: str,
    source_name: str,
    source_file_hash: str,
    error_message: str,
) -> None:
    """Persist failed batch metadata in an isolated transaction after rollback."""
    with session_factory() as err_session:
        with err_session.begin():
            tenant = err_session.execute(
                select(Tenant).where(Tenant.tenant_code == tenant_code)
            ).scalar_one_or_none()
            if tenant is None:
                tenant = Tenant(tenant_code=tenant_code, name=tenant_name)
                err_session.add(tenant)
                err_session.flush()

            err_session.add(
                IngestionBatch(
                    id=batch_id,
                    tenant_id=tenant.id,
                    source_name=source_name,
                    source_type="excel_workbook",
                    status="failed",
                    notes=json.dumps(
                        {
                            "source_file_hash": source_file_hash,
                            "error": error_message[:1500],
                        }
                    ),
                )
            )


def load_validated_workbook(
    session_factory: sessionmaker[Session],
    *,
    batch_id: uuid.UUID,
    tenant_code: str,
    tenant_name: str,
    source_name: str,
    source_file_hash: str,
    accepted_by_sheet: dict[str, list[dict[str, Any]]],
    summary_targets: SummaryControlTargets,
    audit_metadata: dict[str, Any],
    idempotency_key: str | None = None,
    on_duplicate: str = "error",
) -> LoadResult:
    """Persist validated workbook data into PostgreSQL in dependency order."""
    inserted: dict[str, int] = {}

    try:
        with session_factory() as session:
            with session.begin():
                # 1. Tenant
                tenant = session.execute(
                    select(Tenant).where(Tenant.tenant_code == tenant_code)
                ).scalar_one_or_none()
                if tenant is None:
                    tenant = Tenant(tenant_code=tenant_code, name=tenant_name)
                    session.add(tenant)
                    session.flush()
                    inserted["tenants"] = 1
                else:
                    inserted["tenants"] = 0

                # Idempotency check (tenant-scoped file hash / idempotency key)
                existing_batch = _find_completed_batch_by_hash(
                    session, tenant.id, source_file_hash, idempotency_key
                )
                if existing_batch is not None:
                    if on_duplicate == "skip":
                        return LoadResult(
                            batch_id=existing_batch.id,
                            tenant_id=tenant.id,
                            status="skipped_duplicate",
                        )
                    raise DuplicateBatchError(
                        f"File hash {source_file_hash[:12]}... already ingested in batch {existing_batch.id}"
                    )

                # Determine period bounds from Daily sales
                ds_dates = [r["date"] for r in accepted_by_sheet.get("Daily sales", []) if r.get("date")]
                period_start = min(ds_dates) if ds_dates else None
                period_end = max(ds_dates) if ds_dates else None

                # 2. IngestionBatch
                batch_notes = json.dumps(
                    {
                        "source_file_hash": source_file_hash,
                        "idempotency_key": idempotency_key,
                        "audit_metadata_summary": {
                            k: len(v) for k, v in audit_metadata.items()
                        },
                    }
                )
                batch = IngestionBatch(
                    id=batch_id,
                    tenant_id=tenant.id,
                    source_name=source_name,
                    source_type="excel_workbook",
                    period_start=period_start,
                    period_end=period_end,
                    status="processing",
                    notes=batch_notes,
                )
                session.add(batch)
                session.flush()
                inserted["ingestion_batches"] = 1

                # 3. Outlets (single CK record preserved)
                existing_outlets = {
                    o.outlet_code: o
                    for o in session.execute(
                        select(Outlet).where(Outlet.tenant_id == tenant.id)
                    ).scalars()
                }
                outlet_map: dict[str, Outlet] = dict(existing_outlets)
                new_outlets = 0
                for r in accepted_by_sheet.get("Outlets", []):
                    code = r["outlet_code"]
                    if code not in outlet_map:
                        outlet_obj = Outlet(
                            tenant_id=tenant.id,
                            outlet_code=code,
                            outlet_name=r["outlet"],
                            address=r["address"],
                            format=r["format"],
                            seats=r.get("seats"),
                            swiggy_restaurant_id=r.get("swiggy_restaurant_id"),
                            zomato_restaurant_id=r.get("zomato_restaurant_id"),
                            upi_mid=r.get("upi_mid"),
                            card_mid=r.get("card_mid"),
                            outlet_manager=r["outlet_manager"],
                            cashiers=r.get("cashiers"),
                            pos_system=r.get("pos"),
                            is_central_kitchen=(code.upper() == "CK"),
                        )
                        session.add(outlet_obj)
                        outlet_map[code] = outlet_obj
                        new_outlets += 1
                session.flush()
                inserted["outlets"] = new_outlets

                # 4. Vendors
                existing_vendors = {
                    v.vendor_code: v
                    for v in session.execute(
                        select(Vendor).where(Vendor.tenant_id == tenant.id)
                    ).scalars()
                }
                vendor_map: dict[str, Vendor] = dict(existing_vendors)
                new_vendors = 0
                for r in accepted_by_sheet.get("Vendors", []):
                    vcode = r["vendor_id"]
                    if vcode not in vendor_map:
                        v_obj = Vendor(
                            tenant_id=tenant.id,
                            vendor_code=vcode,
                            vendor_name=r["vendor_name"],
                            category=r["category"],
                            status=r["status"],
                            gstin=r.get("gstin"),
                            area=r["area"],
                            credit_days=r["credit_days"],
                            contact_person=r["contact_person"],
                            phone=r["phone"],
                            bank_name=r["bank"],
                            account_number_masked=r["account_no"],
                            onboarded_on=r.get("onboarded_on"),
                        )
                        session.add(v_obj)
                        vendor_map[vcode] = v_obj
                        new_vendors += 1
                session.flush()
                inserted["vendors"] = new_vendors

                # 5. Bank accounts (actual bank accounts only)
                bank_map: dict[str, BankAccount] = {
                    b.account_name: b
                    for b in session.execute(
                        select(BankAccount).where(BankAccount.tenant_id == tenant.id)
                    ).scalars()
                }
                new_banks = 0
                for r in accepted_by_sheet.get("Bank accounts", []):
                    if r["type"] != "Current account":
                        continue
                    if r["account"] not in bank_map:
                        b_obj = BankAccount(
                            tenant_id=tenant.id,
                            account_name=r["account"],
                            bank_name=r["bank"],
                            branch=r.get("branch"),
                            account_number_masked=r.get("account_no"),
                            ifsc_code=r.get("ifsc"),
                            account_type=r["type"],
                            used_for=r.get("used_for"),
                            opening_balance=r.get("opening_balance_1_sep_2026"),
                            opening_balance_date=date(2026, 9, 1),
                        )
                        session.add(b_obj)
                        bank_map[r["account"]] = b_obj
                        new_banks += 1
                session.flush()
                inserted["bank_accounts"] = new_banks

                # 6. Payment channels (UPI/QR, Card acquiring)
                channel_map: dict[str, PaymentChannel] = {
                    c.channel_name: c
                    for c in session.execute(
                        select(PaymentChannel).where(PaymentChannel.tenant_id == tenant.id)
                    ).scalars()
                }
                main_bank = bank_map.get("Main operating account") or next(iter(bank_map.values()), None)
                new_channels = 0
                for r in accepted_by_sheet.get("Bank accounts", []):
                    if r["type"] not in {"Payment gateway", "Card acquiring"}:
                        continue
                    if r["account"] not in channel_map:
                        ch_obj = PaymentChannel(
                            tenant_id=tenant.id,
                            settlement_bank_account_id=main_bank.id if main_bank else None,
                            channel_name=r["account"],
                            provider_name=r["bank"],
                            channel_type=r["type"],
                            settlement_cycle_notes=r.get("used_for"),
                            is_settlement_source=True,
                        )
                        session.add(ch_obj)
                        channel_map[r["account"]] = ch_obj
                        new_channels += 1
                session.flush()
                inserted["payment_channels"] = new_channels

                # 7. Cash-handling accounts
                cash_map: dict[str, CashHandlingAccount] = {
                    c.account_name: c
                    for c in session.execute(
                        select(CashHandlingAccount).where(
                            CashHandlingAccount.tenant_id == tenant.id
                        )
                    ).scalars()
                }
                new_cash = 0
                for r in accepted_by_sheet.get("Bank accounts", []):
                    if r["type"] != "Cash in hand":
                        continue
                    if r["account"] not in cash_map:
                        ca_obj = CashHandlingAccount(
                            tenant_id=tenant.id,
                            outlet_id=None,
                            account_name=r["account"],
                            custodian_type=r["bank"],
                            location_scope=r.get("branch") or "Each outlet",
                            account_type=r["type"],
                            used_for=r.get("used_for"),
                            opening_balance=r.get("opening_balance_1_sep_2026"),
                        )
                        session.add(ca_obj)
                        cash_map[r["account"]] = ca_obj
                        new_cash += 1
                session.flush()
                inserted["cash_handling_accounts"] = new_cash

                # 8. Daily sales
                ds_objs = [
                    DailySale(
                        tenant_id=tenant.id,
                        outlet_id=outlet_map[r["_resolved_outlet_code"]].id,
                        sale_date=r["date"],
                        day_of_week=r["day"],
                        sales_month=r["month"],
                        channel=r["channel"],
                        orders_count=r["orders"],
                        gross_sales=r["gross_sales"],
                        discounts=r["discounts"],
                        loyalty_redeemed=r["loyalty_redeemed"],
                        net_sales=r["net_sales"],
                        gst_at_5_percent=r["gst_at_5_percent"],
                        total_billed=r["total_billed"],
                        cash_amount=r["cash"],
                        upi_amount=r["upi"],
                        card_amount=r["card"],
                        collected_by_aggregator_on_credit=r["collected_by_aggregator_on_credit"],
                        aggregator_commission=r["aggregator_commission"],
                        gst_on_commission=r["gst_on_commission"],
                        penalties=r["penalties"],
                    )
                    for r in accepted_by_sheet.get("Daily sales", [])
                ]
                session.add_all(ds_objs)
                inserted["daily_sales"] = len(ds_objs)

                # 9. Catering invoices
                cat_objs = [
                    CateringInvoice(
                        tenant_id=tenant.id,
                        outlet_id=outlet_map[r["_resolved_outlet_code"]].id,
                        invoice_no=r["invoice_no"],
                        invoice_date=r["invoice_date"],
                        event_date=r["event_date"],
                        client_name=r["client"],
                        billed_by_outlet_label=r["billed_by_outlet"],
                        pax=r["pax"],
                        rate_per_plate=r["rate_per_plate"],
                        gross_amount=r["gross"],
                        discount_amount=r["discount"],
                        net_amount=r["net"],
                        gst_at_5_percent=r["gst_at_5_percent"],
                        invoice_total=r["invoice_total"],
                        credit_days=r["credit_days"],
                        due_date=r["due_date"],
                        amount_received=r["amount_received"],
                        received_on=r.get("received_on"),
                        balance=r["balance"],
                        status=r["status"],
                    )
                    for r in accepted_by_sheet.get("Catering invoices", [])
                ]
                session.add_all(cat_objs)
                inserted["catering_invoices"] = len(cat_objs)

                # 10. Aggregator payouts
                agg_objs = [
                    AggregatorPayout(
                        tenant_id=tenant.id,
                        outlet_id=outlet_map[r["_resolved_outlet_code"]].id,
                        settlement_id=r["settlement_id"],
                        aggregator=r["aggregator"],
                        restaurant_id=r["restaurant_id"],
                        period_from=r["period_from"],
                        period_to=r["period_to"],
                        orders_count=r["orders"],
                        net_order_value=r["net_order_value"],
                        commission=r["commission"],
                        gst_on_commission_18_percent=r["gst_on_commission_18_percent"],
                        penalties=r["penalties"],
                        ads_promotions=r["ads_promotions"],
                        tds_194_o=r["tds_194_o"],
                        payout_expected=r["payout_expected"],
                        payout_date=r["payout_date"],
                        amount_received=r.get("amount_received"),
                        utr=r.get("utr"),
                        difference=r.get("difference"),
                        status=r["status"],
                        remarks=r.get("remarks"),
                    )
                    for r in accepted_by_sheet.get("Aggregator payouts", [])
                ]
                session.add_all(agg_objs)
                inserted["aggregator_payouts"] = len(agg_objs)

                # 11. Purchase invoices
                pi_objs = [
                    PurchaseInvoice(
                        tenant_id=tenant.id,
                        vendor_id=vendor_map[r["_resolved_vendor_code"]].id,
                        outlet_id=outlet_map[r["_resolved_outlet_code"]].id,
                        vendor_invoice_no=r["vendor_invoice_no"],
                        invoice_date=r["invoice_date"],
                        vendor_name_as_on_bill=r["vendor_name_as_on_bill"],
                        vendor_gstin=r.get("vendor_gstin"),
                        bill_to_label=r["bill_to"],
                        category=r["category"],
                        description=r["description"],
                        taxable_value=r["taxable_value"],
                        gst_rate=r["gst_rate"],
                        cgst=r["cgst"],
                        sgst=r["sgst"],
                        igst=r["igst"],
                        invoice_total=r["invoice_total"],
                        due_date=r["due_date"],
                        amount_paid=r["amount_paid"],
                        balance_due=r["balance_due"],
                        payment_status=r["payment_status"],
                        payment_ref=r.get("payment_ref"),
                    )
                    for r in accepted_by_sheet.get("Purchase invoices", [])
                ]
                session.add_all(pi_objs)
                inserted["purchase_invoices"] = len(pi_objs)

                # 12. Vendor payable snapshots
                vp_objs = [
                    VendorPayableSnapshot(
                        tenant_id=tenant.id,
                        vendor_id=vendor_map[r["_resolved_vendor_code"]].id,
                        ingestion_batch_id=batch.id,
                        source_sheet="Vendor payables",
                        source_file=source_name,
                        as_of_date=r["as_of_date"],
                        vendor_name_snapshot=r["vendor_name"],
                        category_snapshot=r["category"],
                        credit_days_snapshot=r["credit_days"],
                        no_of_bills=r["no_of_bills"],
                        invoiced_amount=r["invoiced"],
                        paid_amount=r["paid"],
                        outstanding_amount=r["outstanding"],
                        not_yet_due=r["not_yet_due"],
                        overdue_1_30_days=r["overdue_1_30_days"],
                        overdue_31_60_days=r["overdue_31_60_days"],
                        overdue_61_90_days=r["overdue_61_90_days"],
                        overdue_90_plus_days=r["overdue_90_days"],
                    )
                    for r in accepted_by_sheet.get("Vendor payables", [])
                ]
                session.add_all(vp_objs)
                inserted["vendor_payable_snapshots"] = len(vp_objs)

                # 13. Petty cash expenses
                pc_objs = [
                    PettyCashExpense(
                        tenant_id=tenant.id,
                        outlet_id=outlet_map[r["_resolved_outlet_code"]].id,
                        cash_account_id=(
                            cash_map[r["_resolved_cash_account_name"]].id
                            if r.get("_resolved_cash_account_name") in cash_map
                            else None
                        ),
                        expense_date=r["date"],
                        outlet_name_label=r["outlet"],
                        item=r["item"],
                        paid_to=r.get("paid_to"),
                        amount=r["amount"],
                        bill_available=r["bill_available"],
                        paid_by_cashier=r["paid_by_cashier"],
                    )
                    for r in accepted_by_sheet.get("Petty cash", [])
                ]
                session.add_all(pc_objs)
                inserted["petty_cash_expenses"] = len(pc_objs)

                # 14. Cash-UPI variances
                var_objs = [
                    CashUpiVariance(
                        tenant_id=tenant.id,
                        outlet_id=outlet_map[r["_resolved_outlet_code"]].id,
                        cash_account_id=(
                            cash_map[r["_resolved_cash_account_name"]].id
                            if r.get("_resolved_cash_account_name") in cash_map
                            else None
                        ),
                        payment_channel_id=(
                            channel_map[r["_resolved_payment_channel_name"]].id
                            if r.get("_resolved_payment_channel_name") in channel_map
                            else None
                        ),
                        variance_date=r["date"],
                        outlet_name_label=r["outlet"],
                        cashier=r["cashier"],
                        cash_as_per_pos=r["cash_as_per_pos"],
                        upi_as_per_pos=r["upi_as_per_pos"],
                        cash_counted_at_closing=r["cash_counted_at_closing"],
                        upi_as_per_payment_app_report=r["upi_as_per_payment_app_report"],
                        cash_difference=r["cash_difference"],
                        upi_difference=r["upi_difference"],
                        net_difference=r["net_difference"],
                        cashier_remarks=r.get("cashier_remarks"),
                    )
                    for r in accepted_by_sheet.get("Cash-UPI variance", [])
                ]
                session.add_all(var_objs)
                inserted["cash_upi_variances"] = len(var_objs)

                # 15. Bank statement transactions (strictly linked to actual bank_accounts)
                bs_objs = [
                    BankStatementTransaction(
                        tenant_id=tenant.id,
                        bank_account_id=bank_map[r["_resolved_bank_account_name"]].id,
                        txn_date=r["txn_date"],
                        value_date=r["value_date"],
                        narration=r["narration"],
                        ref_no=r.get("ref_no"),
                        withdrawal_dr=r.get("withdrawal_dr"),
                        deposit_cr=r.get("deposit_cr"),
                        balance=r["balance"],
                        is_opening_balance=(
                            (r.get("narration") or "").strip().upper() == "OPENING BALANCE"
                        ),
                        line_sequence=idx,
                    )
                    for idx, r in enumerate(
                        accepted_by_sheet.get("Bank statement", []), start=1
                    )
                ]
                session.add_all(bs_objs)
                inserted["bank_statement_transactions"] = len(bs_objs)
                session.flush()

                # Post-ingestion reconciliation checks inside same transaction before commit
                post_checks = reconcile_from_database(session, tenant.id, summary_targets)
                failed_checks = [c for c in post_checks if not c.passed]
                if failed_checks:
                    raise DatabaseIngestionError(
                        "Post-ingestion DB reconciliation failed: "
                        + "; ".join(f"{c.check_name} diff={c.difference}" for c in failed_checks)
                    )

                batch.status = "completed"

                model_classes = [
                    Tenant,
                    IngestionBatch,
                    Outlet,
                    Vendor,
                    BankAccount,
                    PaymentChannel,
                    CashHandlingAccount,
                    DailySale,
                    CateringInvoice,
                    AggregatorPayout,
                    PurchaseInvoice,
                    VendorPayableSnapshot,
                    PettyCashExpense,
                    CashUpiVariance,
                    BankStatementTransaction,
                ]
                db_counts: dict[str, int] = {}
                for cls in model_classes:
                    if cls is Tenant:
                        db_counts["tenants"] = int(
                            session.execute(
                                select(func.count()).select_from(Tenant).where(Tenant.id == tenant.id)
                            ).scalar_one()
                        )
                    else:
                        db_counts[cls.__tablename__] = int(
                            session.execute(
                                select(func.count()).select_from(cls).where(cls.tenant_id == tenant.id)
                            ).scalar_one()
                        )

                return LoadResult(
                    batch_id=batch.id,
                    tenant_id=tenant.id,
                    status="completed",
                    inserted_counts=inserted,
                    db_total_counts=db_counts,
                    post_import_reconciliation=post_checks,
                )

    except DuplicateBatchError:
        raise
    except Exception as exc:
        _record_failed_batch(
            session_factory,
            batch_id=batch_id,
            tenant_code=tenant_code,
            tenant_name=tenant_name,
            source_name=source_name,
            source_file_hash=source_file_hash,
            error_message=str(exc),
        )
        if isinstance(exc, DatabaseIngestionError):
            raise
        raise DatabaseIngestionError(f"Database ingestion failed and rolled back: {exc}") from exc
