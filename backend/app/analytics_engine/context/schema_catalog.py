"""Structured database knowledge catalog combining introspected facts and semantic overlays."""

from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import asdict, dataclass, field
from typing import Any

from sqlalchemy import Engine

from .schema_inspector import (
    ColumnInspection,
    ForeignKeyInspection,
    IndexInspection,
    SchemaDriftReport,
    SchemaInspectionSnapshot,
    SchemaInspector,
    UniqueConstraintInspection,
)

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ColumnOverlay:
    """Curated business semantics for an introspected column."""

    description: str
    business_meaning: str
    semantic_role: str  # identifier | date | timestamp | amount | rate | quantity | status | dimension | flag | text | audit
    cautions: tuple[str, ...] = ()


@dataclass(frozen=True)
class TableOverlay:
    """Curated domain classification and analytical querying policy for a table."""

    domain: str
    business_description: str
    grain_description: str
    snapshot_nature: str  # master | transactional | snapshot | audit
    query_permitted: bool = True
    query_policy_note: str = ""
    keywords: tuple[str, ...] = ()
    columns: dict[str, ColumnOverlay] = field(default_factory=dict)


@dataclass(frozen=True)
class CatalogColumn:
    """Unified column knowledge entry sourced from schema introspection + business overlay."""

    name: str
    data_type: str
    pg_type: str | None
    nullable: bool
    primary_key: bool
    is_foreign_key: bool
    is_tenant_key: bool
    default_value: str | None
    description: str
    business_meaning: str
    semantic_role: str
    cautions: tuple[str, ...] = ()


@dataclass(frozen=True)
class CatalogTable:
    """Unified table knowledge entry for context retrieval and future SQL generation."""

    name: str
    schema: str
    domain: str
    business_description: str
    grain_description: str
    snapshot_nature: str
    query_permitted: bool
    query_policy_note: str
    tenant_scoping: str  # root_tenant_table | tenant_owned_composite_fk | tenant_owned_direct
    has_tenant_id: bool
    primary_key: tuple[str, ...]
    foreign_keys: tuple[ForeignKeyInspection, ...]
    unique_constraints: tuple[UniqueConstraintInspection, ...]
    indexes: tuple[IndexInspection, ...]
    check_constraints: tuple[str, ...]
    keywords: tuple[str, ...]
    columns: dict[str, CatalogColumn]

    def column_names(self) -> tuple[str, ...]:
        return tuple(self.columns.keys())


@dataclass(frozen=True)
class SchemaCatalog:
    """Complete deterministic database knowledge catalog."""

    schema_version: str
    structural_fingerprint: str
    source_mode: str
    live_db_inspected: bool
    live_db_error: str | None
    drift_report: SchemaDriftReport | None
    tables: dict[str, CatalogTable]
    consistency_warnings: tuple[str, ...] = ()

    def get_table(self, name: str) -> CatalogTable | None:
        return self.tables.get(name)

    def get_queryable_tables(self) -> dict[str, CatalogTable]:
        return {k: v for k, v in self.tables.items() if v.query_permitted}

    def tables_by_domain(self, domain: str) -> dict[str, CatalogTable]:
        return {k: v for k, v in self.tables.items() if v.domain == domain}

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _col(
    desc: str,
    meaning: str,
    role: str,
    *cautions: str,
) -> ColumnOverlay:
    return ColumnOverlay(
        description=desc,
        business_meaning=meaning,
        semantic_role=role,
        cautions=cautions,
    )


_AUDIT_COLS: dict[str, ColumnOverlay] = {
    "id": _col("Surrogate UUID primary key.", "Unique record identifier.", "identifier"),
    "tenant_id": _col(
        "Owning restaurant tenant UUID.",
        "Mandatory multi-tenant isolation key; must always match server-authenticated tenant context.",
        "identifier",
    ),
    "created_at": _col("Record creation timestamp (UTC).", "Audit creation timestamp.", "timestamp"),
    "updated_at": _col("Record last-update timestamp (UTC).", "Audit update timestamp.", "timestamp"),
}


# Curated semantic annotations for all 15 Phase 1 tables and their columns.
TABLE_OVERLAYS: dict[str, TableOverlay] = {
    "tenants": TableOverlay(
        domain="tenancy",
        business_description="Platform-level restaurant organization accounts sharing the database.",
        grain_description="One row per restaurant organization/tenant.",
        snapshot_nature="master",
        query_permitted=False,
        query_policy_note="Restricted platform root table; tenant identity is injected server-side and must not be queried directly by LLM-generated SQL.",
        keywords=("tenant", "organization", "company", "restaurant group"),
        columns={
            "id": _AUDIT_COLS["id"],
            "tenant_code": _col("Unique short organization code.", "Canonical tenant identifier code.", "identifier"),
            "name": _col("Organization legal or display name.", "Restaurant group name.", "dimension"),
            "base_currency": _col("Reporting currency ISO code (default INR).", "Currency for monetary figures.", "dimension"),
            "is_active": _col("Whether tenant account is active.", "Active status flag.", "flag"),
            "created_at": _AUDIT_COLS["created_at"],
            "updated_at": _AUDIT_COLS["updated_at"],
        },
    ),
    "ingestion_batches": TableOverlay(
        domain="ingestion",
        business_description="Audit and provenance log of workbook imports and financial snapshots.",
        grain_description="One row per workbook ingestion run or attempt.",
        snapshot_nature="audit",
        query_permitted=True,
        query_policy_note="Permitted for data lineage and snapshot provenance queries; filter by tenant_id.",
        keywords=("batch", "import", "upload", "ingestion", "source file", "audit"),
        columns={
            "id": _AUDIT_COLS["id"],
            "tenant_id": _AUDIT_COLS["tenant_id"],
            "source_name": _col("Uploaded workbook filename.", "Original source filename.", "dimension"),
            "source_type": _col("Source format type (e.g. excel_workbook).", "Source ingestion type.", "dimension"),
            "period_start": _col("Earliest operational date in batch.", "Batch coverage start date.", "date"),
            "period_end": _col("Latest operational date in batch.", "Batch coverage end date.", "date"),
            "status": _col("Batch processing state (pending, processing, completed, failed).", "Ingestion lifecycle status.", "status"),
            "notes": _col("Structured JSON metadata (SHA-256 hash, audit counts, error details).", "Batch provenance and error metadata.", "text"),
            "imported_at": _col("Timestamp when batch was recorded.", "Ingestion timestamp.", "timestamp"),
        },
    ),
    "outlets": TableOverlay(
        domain="outlets",
        business_description="Master directory of physical restaurant outlets plus the consolidated Central Kitchen (CK) facility.",
        grain_description="One row per outlet or central facility (exactly one CK row covers Central Kitchen and Staff Canteen).",
        snapshot_nature="master",
        query_permitted=True,
        keywords=("outlet", "branch", "store", "location", "restaurant", "central kitchen", "ck", "staff canteen", "manager"),
        columns={
            **_AUDIT_COLS,
            "outlet_code": _col(
                "Short outlet code (e.g. BLR01..BLR08, CK).",
                "Canonical location code (CK represents the Central Kitchen / Staff Canteen facility).",
                "identifier",
            ),
            "outlet_name": _col("Canonical outlet name (e.g. Koramangala, Central Kitchen).", "Display name for outlet reporting.", "dimension"),
            "address": _col("Physical street address.", "Outlet address.", "text"),
            "format": _col("Operating format (Casual dining, QSR, Takeaway + delivery, Central kitchen + staff canteen).", "Outlet format category.", "dimension"),
            "seats": _col("Dining seat capacity (NULL for CK).", "Seating capacity; NULL when non-dining facility.", "quantity"),
            "swiggy_restaurant_id": _col("Swiggy partner restaurant ID (NULL for CK).", "External Swiggy outlet identifier.", "identifier"),
            "zomato_restaurant_id": _col("Zomato partner restaurant ID (NULL for CK).", "External Zomato outlet identifier.", "identifier"),
            "upi_mid": _col("UPI merchant ID (NULL for CK).", "Paytm/UPI merchant identifier.", "identifier"),
            "card_mid": _col("Card POS merchant ID (NULL for CK).", "Card acquiring merchant identifier.", "identifier"),
            "outlet_manager": _col("Assigned outlet manager name.", "Operations manager.", "dimension"),
            "cashiers": _col("Comma-separated cashier names (NULL for CK).", "Assigned counter cashiers.", "text"),
            "pos_system": _col("POS software name (e.g. Petpooja; NULL for CK).", "Point-of-sale platform.", "dimension"),
            "is_central_kitchen": _col("Boolean flag true only for CK.", "Identifies the Central Kitchen / Staff Canteen hub.", "flag"),
        },
    ),
    "bank_accounts": TableOverlay(
        domain="banking",
        business_description="Actual company bank accounts only (separated from payment gateways and outlet cash counters).",
        grain_description="One row per actual bank account.",
        snapshot_nature="master",
        query_permitted=True,
        keywords=("bank account", "hdfc", "current account", "opening balance", "ifsc"),
        columns={
            **_AUDIT_COLS,
            "account_name": _col("Internal bank account label (e.g. Main operating account).", "Account display name.", "dimension"),
            "bank_name": _col("Bank institution name.", "Banking institution.", "dimension"),
            "branch": _col("Bank branch location.", "Branch name.", "dimension"),
            "account_number_masked": _col("Masked bank account number.", "Masked account reference.", "identifier"),
            "ifsc_code": _col("Masked or full IFSC code.", "Bank IFSC identifier.", "identifier"),
            "account_type": _col("Bank account classification (e.g. Current account).", "Account type.", "dimension"),
            "used_for": _col("Operational description of account purpose.", "Usage summary.", "text"),
            "opening_balance": _col("Opening balance as of opening_balance_date.", "Initial bank ledger balance.", "amount"),
            "opening_balance_date": _col("Date of opening_balance.", "Opening balance effective date.", "date"),
            "is_active": _col("Whether bank account is active.", "Active status flag.", "flag"),
        },
    ),
    "payment_channels": TableOverlay(
        domain="banking",
        business_description="Electronic payment collection/acquiring methods (UPI/QR, Card POS) that settle next day into bank_accounts.",
        grain_description="One row per electronic payment channel.",
        snapshot_nature="master",
        query_permitted=True,
        keywords=("payment channel", "upi", "qr", "card", "paytm", "pos", "settlement"),
        columns={
            **_AUDIT_COLS,
            "settlement_bank_account_id": _col(
                "Target bank_accounts UUID where settlements deposit.",
                "Settlement destination bank account.",
                "identifier",
                "Nullable optional FK.",
            ),
            "channel_name": _col("Payment channel label (e.g. UPI / QR collections, Card machines).", "Channel name.", "dimension"),
            "provider_name": _col("Gateway or acquirer provider (e.g. via Paytm for Business, HDFC Bank POS).", "Acquirer/gateway name.", "dimension"),
            "channel_type": _col("Classification (Payment gateway, Card acquiring).", "Channel category.", "dimension"),
            "settlement_cycle_notes": _col("Notes describing settlement timing and fee netting.", "Settlement behavior notes.", "text"),
            "is_settlement_source": _col(
                "True when bank credits from this channel are settlements of POS sales.",
                "Prevents double-counting settlement credits as new sales revenue.",
                "flag",
            ),
            "is_active": _col("Whether payment channel is active.", "Active status flag.", "flag"),
        },
    ),
    "cash_handling_accounts": TableOverlay(
        domain="treasury",
        business_description="Physical outlet cash-counter accounts/locations used for petty cash and periodic bank cash deposits.",
        grain_description="One row per cash-handling account (either tenant-wide 'Each outlet' or outlet-specific).",
        snapshot_nature="master",
        query_permitted=True,
        keywords=("outlet cash", "cash counter", "cash in hand", "cash handling"),
        columns={
            **_AUDIT_COLS,
            "outlet_id": _col("Optional outlets UUID (NULL when representing all outlet counters).", "Specific outlet link if scoped.", "identifier"),
            "account_name": _col("Cash account label (e.g. Outlet cash).", "Cash counter account name.", "dimension"),
            "custodian_type": _col("Custodian category (e.g. Cash counter).", "Physical custodian type.", "dimension"),
            "location_scope": _col("Scope label (e.g. Each outlet or specific outlet name).", "Location coverage.", "dimension"),
            "account_type": _col("Account classification (e.g. Cash in hand).", "Account type.", "dimension"),
            "used_for": _col("Operational description of counter cash usage.", "Usage notes.", "text"),
            "opening_balance": _col("Optional opening cash balance (NULL when untracked).", "Initial cash balance.", "amount"),
            "is_active": _col("Whether cash-handling account is active.", "Active status flag.", "flag"),
        },
    ),
    "daily_sales": TableOverlay(
        domain="sales",
        business_description="Daily POS sales aggregated per outlet, calendar date, and sales channel (Dine-in, Takeaway, Swiggy, Zomato, Catering).",
        grain_description="One row per (tenant_id, outlet_id, sale_date, channel).",
        snapshot_nature="transactional",
        query_permitted=True,
        keywords=("sales", "revenue", "daily sales", "pos", "gross sales", "net sales", "discount", "loyalty", "gst", "channel", "dine-in", "takeaway", "swiggy", "zomato", "orders"),
        columns={
            **_AUDIT_COLS,
            "outlet_id": _col("Selling outlet UUID.", "References outlets.id.", "identifier"),
            "sale_date": _col("Calendar date of POS sales.", "Transaction business date.", "date"),
            "day_of_week": _col("Short weekday name (Mon..Sun).", "Day of week label.", "dimension"),
            "sales_month": _col("Month label (e.g. Sep-2026).", "Reporting month string.", "dimension"),
            "channel": _col(
                "Sales channel: Dine-in, Takeaway, Swiggy, Zomato, or Catering.",
                "Order channel classification.",
                "dimension",
                "Catering channel rows here represent event-day POS revenue recognition; do not add to catering_invoices.invoice_total.",
            ),
            "orders_count": _col("Total completed orders for the day and channel.", "Order volume.", "quantity"),
            "gross_sales": _col("Sales before discounts, loyalty redemptions, and GST.", "Pre-discount gross revenue.", "amount"),
            "discounts": _col("Promotional and bill discounts deducted from gross_sales.", "Total discount amount.", "amount"),
            "loyalty_redeemed": _col("Loyalty points value redeemed by customers.", "Loyalty deduction from gross_sales.", "amount"),
            "net_sales": _col(
                "gross_sales minus discounts and loyalty_redeemed (pre-GST).",
                "Canonical operational revenue metric matching Summary net sales.",
                "amount",
                "Do not add bank settlement deposits or aggregator payouts to net_sales.",
            ),
            "gst_at_5_percent": _col("5% GST collected on net_sales.", "Output GST tax on food sales.", "amount"),
            "total_billed": _col("net_sales plus gst_at_5_percent.", "Total customer/aggregator billed value incl. GST.", "amount"),
            "cash_amount": _col("Portion of total_billed paid in cash.", "Cash collection at counter.", "amount"),
            "upi_amount": _col("Portion of total_billed paid via UPI/QR.", "UPI POS collection (settles next day to bank).", "amount"),
            "card_amount": _col("Portion of total_billed paid via card POS.", "Card POS collection (settles next day net of MDR).", "amount"),
            "collected_by_aggregator_on_credit": _col(
                "Portion of total_billed collected on credit by Swiggy/Zomato/catering clients.",
                "Receivable amount not collected directly at POS counter.",
                "amount",
            ),
            "aggregator_commission": _col("Aggregator platform commission recorded on POS export.", "Commission expense on Swiggy/Zomato rows.", "amount"),
            "gst_on_commission": _col("GST charged on aggregator_commission.", "Tax on aggregator commission.", "amount"),
            "penalties": _col("Penalties deducted by aggregator.", "Order rejection/SLA penalty deductions.", "amount"),
        },
    ),
    "catering_invoices": TableOverlay(
        domain="catering",
        business_description="B2B corporate and event catering invoices with credit terms, receipts, and receivable balances.",
        grain_description="One row per catering invoice (invoice_no).",
        snapshot_nature="transactional",
        query_permitted=True,
        keywords=("catering", "catering receivable", "catering invoice", "event", "client", "pax", "receivable"),
        columns={
            **_AUDIT_COLS,
            "outlet_id": _col("Billing outlet UUID.", "References outlets.id via billed_by_outlet.", "identifier"),
            "invoice_no": _col("Unique catering invoice number (e.g. NO/CAT/260101).", "Business invoice identifier.", "identifier"),
            "invoice_date": _col("Date invoice was issued.", "Billing date.", "date"),
            "event_date": _col("Date catering event took place.", "Event service date.", "date"),
            "client_name": _col("Corporate or event client name.", "Customer name.", "dimension"),
            "billed_by_outlet_label": _col("Original outlet label from workbook.", "Preserved billing outlet text.", "dimension"),
            "pax": _col("Number of guests/plates billed.", "Headcount quantity.", "quantity"),
            "rate_per_plate": _col("Price charged per plate (INR).", "Unit plate rate.", "amount"),
            "gross_amount": _col("pax * rate_per_plate before discount and GST.", "Gross catering value.", "amount"),
            "discount_amount": _col("Discount applied to gross_amount.", "Catering discount.", "amount"),
            "net_amount": _col("gross_amount minus discount_amount (pre-GST).", "Net catering value.", "amount"),
            "gst_at_5_percent": _col("5% GST charged on net_amount.", "Output GST.", "amount"),
            "invoice_total": _col(
                "Total invoice amount incl. GST.",
                "Total receivable billed to client.",
                "amount",
                "Already reflected in daily_sales Catering channel; do not double-count as extra sales.",
            ),
            "credit_days": _col("Payment credit term in days.", "Allowed credit days.", "quantity"),
            "due_date": _col("Payment due date.", "Receivable due date.", "date"),
            "amount_received": _col("Cash/bank amount collected so far.", "Collected receipts.", "amount"),
            "received_on": _col("Date receipt was recorded (NULL if unpaid).", "Collection date.", "date"),
            "balance": _col("Remaining open catering receivable (invoice_total - amount_received).", "Open catering receivable balance.", "amount"),
            "status": _col("Collection status (Paid, Part paid, Overdue, Not due).", "Receivable status.", "status"),
        },
    ),
    "aggregator_payouts": TableOverlay(
        domain="aggregators",
        business_description="Weekly Swiggy and Zomato settlement statements comparing expected payouts to bank receipts.",
        grain_description="One row per weekly outlet-aggregator settlement statement (settlement_id).",
        snapshot_nature="transactional",
        query_permitted=True,
        keywords=("aggregator", "swiggy", "zomato", "payout", "settlement", "short receipt", "utr", "commission", "tds"),
        columns={
            **_AUDIT_COLS,
            "outlet_id": _col("Outlet UUID resolved via aggregator restaurant_id.", "References outlets.id.", "identifier"),
            "settlement_id": _col("Unique settlement statement ID.", "Aggregator batch identifier.", "identifier"),
            "aggregator": _col("Platform name (Swiggy or Zomato).", "Aggregator platform.", "dimension"),
            "restaurant_id": _col("Aggregator-assigned restaurant ID stored as text.", "External partner ID.", "identifier"),
            "period_from": _col("Settlement cycle start date.", "Payout window start.", "date"),
            "period_to": _col("Settlement cycle end date.", "Payout window end.", "date"),
            "orders_count": _col("Orders included in settlement period.", "Settled order count.", "quantity"),
            "net_order_value": _col("Net order value before aggregator deductions.", "Gross aggregator settlement base.", "amount"),
            "commission": _col("Platform commission charged.", "Aggregator commission deduction.", "amount"),
            "gst_on_commission_18_percent": _col("18% GST on aggregator commission.", "Tax deduction on commission.", "amount"),
            "penalties": _col("Aggregator penalty deductions.", "Penalty deductions.", "amount"),
            "ads_promotions": _col("Ad and promotion spend deducted.", "Marketing spend deduction.", "amount"),
            "tds_194_o": _col("TDS deducted under Section 194-O.", "Tax deducted at source.", "amount"),
            "payout_expected": _col(
                "Net expected bank payout after deductions.",
                "Expected settlement receivable.",
                "amount",
                "Represents movement of already-recorded aggregator sales, not new revenue.",
            ),
            "payout_date": _col("Scheduled or actual payout date.", "Settlement payout date.", "date"),
            "amount_received": _col(
                "Actual cash received in bank (NULL when Pending/Not received).",
                "Settled bank receipt amount.",
                "amount",
                "Never treat NULL as 0 or received.",
            ),
            "utr": _col("Bank UTR reference (NULL when not received).", "Settlement transfer reference.", "identifier"),
            "difference": _col(
                "amount_received minus payout_expected (negative indicates short receipt; NULL when unreceived).",
                "Short-receipt variance.",
                "amount",
            ),
            "status": _col("Settlement status (Reconciled, Short received, Not received, Pending - not yet due).", "Reconciliation status.", "status"),
            "remarks": _col("Follow-up remarks (e.g. Check with KAM, Ticket raised).", "Exception notes.", "text"),
        },
    ),
    "vendors": TableOverlay(
        domain="procurement",
        business_description="Supplier/vendor master directory including active and inactive vendors.",
        grain_description="One row per vendor (vendor_code).",
        snapshot_nature="master",
        query_permitted=True,
        keywords=("vendor", "supplier", "gstin", "credit days", "procurement"),
        columns={
            **_AUDIT_COLS,
            "vendor_code": _col("Canonical vendor code (V001..V100).", "Stable vendor identifier.", "identifier"),
            "vendor_name": _col("Canonical supplier name.", "Master vendor name.", "dimension"),
            "category": _col("Supply category (e.g. Dairy, Vegetables & Fruits, LPG / Fuel).", "Spend category.", "dimension"),
            "status": _col("Vendor status (Active or Inactive).", "Vendor active status.", "status"),
            "gstin": _col("Vendor GSTIN (NULL for unregistered suppliers).", "Tax registration ID.", "identifier"),
            "area": _col("Supplier market/area in Bengaluru.", "Supplier locality.", "dimension"),
            "credit_days": _col("Agreed credit period in days.", "Vendor credit terms.", "quantity"),
            "contact_person": _col("Primary supplier contact.", "Contact person.", "dimension"),
            "phone": _col("Masked phone number.", "Contact phone.", "identifier"),
            "bank_name": _col("Vendor bank name.", "Beneficiary bank.", "dimension"),
            "account_number_masked": _col("Masked vendor bank account number.", "Beneficiary account reference.", "identifier"),
            "onboarded_on": _col("Vendor onboarding date (nullable).", "Onboarding date.", "date"),
        },
    ),
    "purchase_invoices": TableOverlay(
        domain="procurement",
        business_description="Individual vendor purchase bills across outlets, Central Kitchen, and Staff Canteen.",
        grain_description="One row per vendor invoice (tenant_id, vendor_id, vendor_invoice_no).",
        snapshot_nature="transactional",
        query_permitted=True,
        keywords=("purchase", "purchases", "purchase invoice", "bill", "expense", "gst", "taxable", "amount paid", "balance due", "bill_to", "central kitchen", "staff canteen"),
        columns={
            **_AUDIT_COLS,
            "vendor_id": _col("Resolved master vendors.id UUID.", "Canonical vendor foreign key.", "identifier"),
            "outlet_id": _col(
                "Billed outlet UUID.",
                "References outlets.id; both Central Kitchen - Bommasandra and Staff Canteen (CK) link to CK.",
                "identifier",
                "Use bill_to_label to separate Central Kitchen vs Staff Canteen purchases.",
            ),
            "vendor_invoice_no": _col("Supplier bill/invoice number.", "Vendor bill reference.", "identifier"),
            "invoice_date": _col("Vendor invoice date.", "Purchase transaction date.", "date"),
            "vendor_name_as_on_bill": _col(
                "Exact vendor name printed on bill.",
                "Preserves original bill spelling variations.",
                "dimension",
                "Use vendors.vendor_name for canonical grouping.",
            ),
            "vendor_gstin": _col("Supplier GSTIN printed on bill (nullable).", "Bill GSTIN.", "identifier"),
            "bill_to_label": _col(
                "Original bill_to destination label from workbook.",
                "Distinguishes Central Kitchen - Bommasandra vs Staff Canteen (CK) under outlet CK.",
                "dimension",
            ),
            "category": _col("Purchased item category.", "Expense category.", "dimension"),
            "description": _col("Line description of goods or service.", "Purchase description.", "text"),
            "taxable_value": _col("Pre-GST taxable purchase amount.", "Base purchase cost before tax.", "amount"),
            "gst_rate": _col("GST rate fraction (0.0000, 0.0500, 0.1800).", "Tax rate.", "rate"),
            "cgst": _col("Central GST amount.", "Input CGST.", "amount"),
            "sgst": _col("State GST amount.", "Input SGST.", "amount"),
            "igst": _col("Integrated GST amount.", "Input IGST.", "amount"),
            "invoice_total": _col("Total purchase bill amount incl. GST.", "Total billed purchase obligation.", "amount"),
            "due_date": _col("Payment due date.", "Payable due date.", "date"),
            "amount_paid": _col("Amount paid against this invoice.", "Settled invoice amount.", "amount"),
            "balance_due": _col("Unpaid invoice balance (invoice_total - amount_paid).", "Open invoice payable.", "amount"),
            "payment_status": _col("Invoice payment status (Paid, Part paid, Unpaid).", "Settlement status.", "status"),
            "payment_ref": _col(
                "Optional bank payment reference.",
                "Soft link to bank_statement_transactions.ref_no; may be shared across batch payments or NULL.",
                "identifier",
                "10 Paid/Part paid invoices have NULL payment_ref; never fabricate missing references.",
            ),
        },
    ),
    "vendor_payable_snapshots": TableOverlay(
        domain="payables",
        business_description="Imported point-in-time vendor aging snapshots (e.g. as of 2026-11-30) with batch provenance.",
        grain_description="One row per (tenant_id, vendor_id, as_of_date, source_sheet).",
        snapshot_nature="snapshot",
        query_permitted=True,
        keywords=("vendor payable", "payable", "payables", "outstanding", "aging", "overdue", "snapshot", "not yet due"),
        columns={
            **_AUDIT_COLS,
            "vendor_id": _col("Master vendor UUID.", "References vendors.id.", "identifier"),
            "ingestion_batch_id": _col("Source ingestion_batches.id UUID (nullable).", "Import batch provenance.", "identifier"),
            "source_sheet": _col("Worksheet name (Vendor payables).", "Source worksheet provenance.", "dimension"),
            "source_file": _col("Source filename.", "Originating file provenance.", "dimension"),
            "as_of_date": _col("Snapshot cutoff date (e.g. 2026-11-30).", "Point-in-time aging cutoff date.", "date"),
            "vendor_name_snapshot": _col("Vendor name at snapshot time.", "Preserved snapshot vendor name.", "dimension"),
            "category_snapshot": _col("Vendor category at snapshot time.", "Snapshot spend category.", "dimension"),
            "credit_days_snapshot": _col("Credit days at snapshot time.", "Snapshot credit terms.", "quantity"),
            "no_of_bills": _col("Number of bills summarized in snapshot.", "Bill count in snapshot.", "quantity"),
            "invoiced_amount": _col("Snapshot total invoiced amount.", "Point-in-time cumulative invoiced total.", "amount"),
            "paid_amount": _col("Snapshot total paid amount.", "Point-in-time cumulative paid total.", "amount"),
            "outstanding_amount": _col(
                "Snapshot total unpaid vendor balance as of as_of_date.",
                "Vendor outstanding payable snapshot.",
                "amount",
                "Do not sum across multiple as_of_date snapshots or treat as individual invoices.",
            ),
            "not_yet_due": _col("Outstanding amount not yet past due_date.", "Current non-overdue aging bucket.", "amount"),
            "overdue_1_30_days": _col("Outstanding amount 1-30 days overdue.", "1-30 day aging bucket.", "amount"),
            "overdue_31_60_days": _col("Outstanding amount 31-60 days overdue.", "31-60 day aging bucket.", "amount"),
            "overdue_61_90_days": _col("Outstanding amount 61-90 days overdue.", "61-90 day aging bucket.", "amount"),
            "overdue_90_plus_days": _col("Outstanding amount >90 days overdue.", "90+ day aging bucket.", "amount"),
        },
    ),
    "petty_cash_expenses": TableOverlay(
        domain="treasury",
        business_description="Small counter-cash expenses paid directly by outlet cashiers before depositing cash.",
        grain_description="One row per counter petty cash voucher/expense.",
        snapshot_nature="transactional",
        query_permitted=True,
        keywords=("petty cash", "cash expense", "cashier", "counter expense", "bill available"),
        columns={
            **_AUDIT_COLS,
            "outlet_id": _col("Outlet UUID where cash was spent.", "References outlets.id.", "identifier"),
            "cash_account_id": _col("Optional cash_handling_accounts.id UUID.", "Counter cash account link.", "identifier"),
            "expense_date": _col("Date petty cash was disbursed.", "Expense date.", "date"),
            "outlet_name_label": _col("Original outlet label from sheet.", "Preserved outlet label.", "dimension"),
            "item": _col("Purchased item or service description.", "Expense item.", "dimension"),
            "paid_to": _col("Payee/shop description (nullable).", "Payee name.", "dimension"),
            "amount": _col("Cash amount paid (INR).", "Petty cash expenditure.", "amount"),
            "bill_available": _col("Whether physical supporting bill/receipt exists.", "Supporting receipt flag.", "flag"),
            "paid_by_cashier": _col("Name of cashier who made payment.", "Disbursing cashier.", "dimension"),
        },
    ),
    "cash_upi_variances": TableOverlay(
        domain="treasury",
        business_description="Daily closing cash count and UPI payment-app report variances against POS totals.",
        grain_description="One row per (tenant_id, outlet_id, variance_date).",
        snapshot_nature="transactional",
        query_permitted=True,
        keywords=("variance", "cash difference", "upi difference", "shortage", "closing count", "reconciliation"),
        columns={
            **_AUDIT_COLS,
            "outlet_id": _col("Outlet UUID.", "References outlets.id.", "identifier"),
            "cash_account_id": _col("Optional cash_handling_accounts.id UUID.", "Counter cash account link.", "identifier"),
            "payment_channel_id": _col("Optional payment_channels.id UUID (UPI/QR channel).", "Electronic channel link.", "identifier"),
            "variance_date": _col("Closing date of cash/UPI count.", "Reconciliation date.", "date"),
            "outlet_name_label": _col("Normalized/source outlet name.", "Preserved outlet label.", "dimension"),
            "cashier": _col("Cashier responsible at closing.", "Closing cashier.", "dimension"),
            "cash_as_per_pos": _col("POS-recorded counter cash sales (Dine-in + Takeaway).", "Expected cash per POS.", "amount"),
            "upi_as_per_pos": _col("POS-recorded UPI sales (Dine-in + Takeaway).", "Expected UPI per POS.", "amount"),
            "cash_counted_at_closing": _col("Actual physical cash counted at closing.", "Physical closing cash.", "amount"),
            "upi_as_per_payment_app_report": _col("Actual UPI total reported by payment app.", "Payment app settled/reported UPI.", "amount"),
            "cash_difference": _col("cash_counted_at_closing - cash_as_per_pos (negative = short).", "Cash over/short variance.", "amount"),
            "upi_difference": _col("upi_as_per_payment_app_report - upi_as_per_pos.", "UPI over/short variance.", "amount"),
            "net_difference": _col("cash_difference + upi_difference.", "Combined cash + UPI net shortage/excess.", "amount"),
            "cashier_remarks": _col("Explanation notes (e.g. UPI rung as cash; nullable).", "Variance root-cause note.", "text"),
        },
    ),
    "bank_statement_transactions": TableOverlay(
        domain="banking",
        business_description="Chronological bank account statement ledger lines linked strictly to actual bank_accounts.",
        grain_description="One row per bank statement line (plus opening balance row where is_opening_balance = true).",
        snapshot_nature="transactional",
        query_permitted=True,
        keywords=("bank statement", "bank", "deposit", "withdrawal", "inflow", "outflow", "closing balance", "opening balance", "narration", "ref_no", "neft", "imps"),
        columns={
            **_AUDIT_COLS,
            "bank_account_id": _col("Actual bank_accounts.id UUID.", "References bank_accounts only.", "identifier"),
            "txn_date": _col("Bank transaction posting date.", "Transaction date.", "date"),
            "value_date": _col("Bank value date.", "Value settlement date.", "date"),
            "narration": _col(
                "Original bank narration text preserved verbatim (may be truncated).",
                "Bank description text.",
                "text",
                "Narrations may be cut short by bank export; never assume full text.",
            ),
            "ref_no": _col("Unique bank reference number (NULL on OPENING BALANCE row).", "Bank transaction reference.", "identifier"),
            "withdrawal_dr": _col(
                "Debit/withdrawal outflow amount (NULL on credits and opening balance).",
                "Bank cash outflow.",
                "amount",
                "NULL means not a debit; do not conflate NULL with zero.",
            ),
            "deposit_cr": _col(
                "Credit/deposit inflow amount (NULL on debits and opening balance).",
                "Bank cash inflow.",
                "amount",
                "Includes UPI/card/aggregator/catering settlements; never count as additional sales revenue.",
            ),
            "balance": _col(
                "Running bank balance after transaction (closing balance on latest line_sequence).",
                "Running cash balance.",
                "amount",
                "Do not SUM(balance) across rows; use closing/latest balance or opening + inflows - outflows.",
            ),
            "is_opening_balance": _col(
                "True only on the OPENING BALANCE row.",
                "Distinguishes initial balance row from operating inflows/outflows.",
                "flag",
            ),
            "line_sequence": _col("1-based intra-statement line ordering.", "Preserves exact bank statement order for closing balance.", "quantity"),
        },
    ),
}


def _determine_tenant_scoping(table_name: str, inspection: Any) -> str:
    if table_name == "tenants":
        return "root_tenant_table"
    has_composite = any(
        fk.is_tenant_scoped and fk.referred_table != "tenants"
        for fk in inspection.foreign_keys
    )
    return "tenant_owned_composite_fk" if has_composite else "tenant_owned_direct"


class SchemaCatalogBuilder:
    """Builds a validated SchemaCatalog from SchemaInspector + curated overlays."""

    def __init__(self, inspector: SchemaInspector | None = None) -> None:
        self._inspector = inspector or SchemaInspector()

    def build(
        self,
        *,
        include_live_db: bool = True,
        engine: Engine | None = None,
    ) -> SchemaCatalog:
        """Inspect schema and assemble the complete database knowledge catalog."""
        snapshot: SchemaInspectionSnapshot = self._inspector.inspect(
            include_live_db=include_live_db, engine=engine
        )
        warnings: list[str] = []
        catalog_tables: dict[str, CatalogTable] = {}

        for tname, tinsp in sorted(snapshot.tables.items()):
            overlay = TABLE_OVERLAYS.get(tname)
            if overlay is None:
                warnings.append(f"Table '{tname}' has no curated TableOverlay; using generic defaults.")
                overlay = TableOverlay(
                    domain="unclassified",
                    business_description=f"Database table {tname}.",
                    grain_description="Undocumented grain.",
                    snapshot_nature="transactional",
                    query_permitted=False,
                    query_policy_note="Unannotated table requires review before querying.",
                )

            actual_col_names = {c.name for c in tinsp.columns}
            for extra_col in sorted(set(overlay.columns) - actual_col_names):
                warnings.append(
                    f"Overlay defines unknown column '{tname}.{extra_col}' not present in model metadata."
                )

            cat_columns: dict[str, CatalogColumn] = {}
            for col_insp in tinsp.columns:
                col_overlay = overlay.columns.get(col_insp.name)
                if col_overlay is None:
                    warnings.append(
                        f"Column '{tname}.{col_insp.name}' missing curated ColumnOverlay."
                    )
                    col_overlay = ColumnOverlay(
                        description=f"Column {col_insp.name}",
                        business_meaning=f"Column {col_insp.name} of {tname}.",
                        semantic_role="dimension",
                    )

                cat_columns[col_insp.name] = CatalogColumn(
                    name=col_insp.name,
                    data_type=col_insp.sa_type,
                    pg_type=col_insp.pg_type,
                    nullable=col_insp.nullable,
                    primary_key=col_insp.primary_key,
                    is_foreign_key=col_insp.is_foreign_key,
                    is_tenant_key=col_insp.is_tenant_key,
                    default_value=col_insp.default_value,
                    description=col_overlay.description,
                    business_meaning=col_overlay.business_meaning,
                    semantic_role=col_overlay.semantic_role,
                    cautions=col_overlay.cautions,
                )

            catalog_tables[tname] = CatalogTable(
                name=tname,
                schema=tinsp.schema,
                domain=overlay.domain,
                business_description=overlay.business_description,
                grain_description=overlay.grain_description,
                snapshot_nature=overlay.snapshot_nature,
                query_permitted=overlay.query_permitted,
                query_policy_note=overlay.query_policy_note,
                tenant_scoping=_determine_tenant_scoping(tname, tinsp),
                has_tenant_id=tinsp.has_tenant_id,
                primary_key=tinsp.primary_key_columns,
                foreign_keys=tinsp.foreign_keys,
                unique_constraints=tinsp.unique_constraints,
                indexes=tinsp.indexes,
                check_constraints=tinsp.check_constraints,
                keywords=overlay.keywords,
                columns=cat_columns,
            )

        if warnings:
            for w in warnings:
                logger.warning("SchemaCatalog consistency warning: %s", w)

        overlay_hash = hashlib.sha256(
            json.dumps(
                {k: asdict(v) for k, v in sorted(TABLE_OVERLAYS.items())},
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
        ).hexdigest()[:8]
        schema_version = f"{snapshot.fingerprint}-{overlay_hash}"

        return SchemaCatalog(
            schema_version=schema_version,
            structural_fingerprint=snapshot.fingerprint,
            source_mode=snapshot.source_mode,
            live_db_inspected=snapshot.live_db_inspected,
            live_db_error=snapshot.live_db_error,
            drift_report=snapshot.drift_report,
            tables=catalog_tables,
            consistency_warnings=tuple(warnings),
        )
