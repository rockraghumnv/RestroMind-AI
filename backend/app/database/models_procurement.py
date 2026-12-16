"""Procurement, purchase invoice, and vendor payable snapshot ORM models."""

from __future__ import annotations

import uuid
from datetime import date
from decimal import Decimal

from sqlalchemy import (
    CheckConstraint,
    Date,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .base import Base, TimestampMixin, UUIDPrimaryKeyMixin


class Vendor(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Supplier/vendor master (Vendors sheet)."""

    __tablename__ = "vendors"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_vendors_tenant_id_id"),
        UniqueConstraint("tenant_id", "vendor_code", name="uq_vendors_tenant_code"),
        CheckConstraint("credit_days >= 0", name="credit_days_non_negative"),
        Index("ix_vendors_tenant_status", "tenant_id", "status"),
        Index("ix_vendors_tenant_category", "tenant_id", "category"),
    )

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("tenants.id", ondelete="RESTRICT"),
        nullable=False,
    )
    vendor_code: Mapped[str] = mapped_column(String(30), nullable=False)
    vendor_name: Mapped[str] = mapped_column(String(255), nullable=False)
    category: Mapped[str] = mapped_column(String(100), nullable=False)
    status: Mapped[str] = mapped_column(String(30), nullable=False)
    gstin: Mapped[str | None] = mapped_column(String(20), nullable=True)
    area: Mapped[str] = mapped_column(String(120), nullable=False)
    credit_days: Mapped[int] = mapped_column(Integer, nullable=False)
    contact_person: Mapped[str] = mapped_column(String(120), nullable=False)
    phone: Mapped[str] = mapped_column(String(30), nullable=False)
    bank_name: Mapped[str] = mapped_column(String(120), nullable=False)
    account_number_masked: Mapped[str] = mapped_column(String(50), nullable=False)
    onboarded_on: Mapped[date | None] = mapped_column(Date, nullable=True)

    tenant: Mapped["Tenant"] = relationship(back_populates="vendors")
    purchase_invoices: Mapped[list["PurchaseInvoice"]] = relationship(
        back_populates="vendor",
        overlaps="purchase_invoices",
    )
    payable_snapshots: Mapped[list["VendorPayableSnapshot"]] = relationship(
        back_populates="vendor",
        overlaps="vendor_payable_snapshots",
    )


class PurchaseInvoice(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Vendor purchase bills linked to vendors and outlets (including single CK outlet)."""

    __tablename__ = "purchase_invoices"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "vendor_id",
            "vendor_invoice_no",
            name="uq_purchase_invoices_tenant_vendor_inv_no",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "vendor_id"],
            ["vendors.tenant_id", "vendors.id"],
            ondelete="RESTRICT",
            name="fk_purchase_invoices_tenant_vendor",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "outlet_id"],
            ["outlets.tenant_id", "outlets.id"],
            ondelete="RESTRICT",
            name="fk_purchase_invoices_tenant_outlet",
        ),
        Index("ix_purchase_invoices_tenant_invoice_date", "tenant_id", "invoice_date"),
        Index("ix_purchase_invoices_tenant_outlet", "tenant_id", "outlet_id"),
        Index("ix_purchase_invoices_tenant_payment_status", "tenant_id", "payment_status"),
        Index("ix_purchase_invoices_tenant_payment_ref", "tenant_id", "payment_ref"),
    )

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("tenants.id", ondelete="RESTRICT"),
        nullable=False,
    )
    vendor_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    outlet_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    vendor_invoice_no: Mapped[str] = mapped_column(String(80), nullable=False)
    invoice_date: Mapped[date] = mapped_column(Date, nullable=False)
    vendor_name_as_on_bill: Mapped[str] = mapped_column(String(255), nullable=False)
    vendor_gstin: Mapped[str | None] = mapped_column(String(20), nullable=True)
    bill_to_label: Mapped[str] = mapped_column(String(120), nullable=False)
    category: Mapped[str] = mapped_column(String(100), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    taxable_value: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    gst_rate: Mapped[Decimal] = mapped_column(Numeric(6, 4), nullable=False)
    cgst: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    sgst: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    igst: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    invoice_total: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    due_date: Mapped[date] = mapped_column(Date, nullable=False)
    amount_paid: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    balance_due: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    payment_status: Mapped[str] = mapped_column(String(40), nullable=False)
    payment_ref: Mapped[str | None] = mapped_column(String(80), nullable=True)

    vendor: Mapped["Vendor"] = relationship(
        back_populates="purchase_invoices",
        foreign_keys=[vendor_id],
        overlaps="purchase_invoices",
    )
    outlet: Mapped["Outlet"] = relationship(
        back_populates="purchase_invoices",
        foreign_keys=[outlet_id],
        overlaps="purchase_invoices,vendor",
    )


class VendorPayableSnapshot(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Imported point-in-time vendor payable & aging snapshot (Vendor payables sheet)."""

    __tablename__ = "vendor_payable_snapshots"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "vendor_id",
            "as_of_date",
            "source_sheet",
            name="uq_vendor_payable_snapshots_tenant_vendor_date_sheet",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "vendor_id"],
            ["vendors.tenant_id", "vendors.id"],
            ondelete="RESTRICT",
            name="fk_vendor_payable_snapshots_tenant_vendor",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "ingestion_batch_id"],
            ["ingestion_batches.tenant_id", "ingestion_batches.id"],
            ondelete="RESTRICT",
            name="fk_vendor_payable_snapshots_tenant_batch",
        ),
        CheckConstraint("no_of_bills >= 0", name="no_of_bills_non_negative"),
        CheckConstraint("credit_days_snapshot >= 0", name="credit_days_non_negative"),
        Index(
            "ix_vendor_payable_snapshots_tenant_as_of_date", "tenant_id", "as_of_date"
        ),
        Index(
            "ix_vendor_payable_snapshots_tenant_batch",
            "tenant_id",
            "ingestion_batch_id",
        ),
    )

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("tenants.id", ondelete="RESTRICT"),
        nullable=False,
    )
    vendor_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    ingestion_batch_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), nullable=True
    )
    source_sheet: Mapped[str] = mapped_column(
        String(100), nullable=False, server_default="Vendor payables"
    )
    source_file: Mapped[str | None] = mapped_column(String(255), nullable=True)
    as_of_date: Mapped[date] = mapped_column(Date, nullable=False)
    vendor_name_snapshot: Mapped[str] = mapped_column(String(255), nullable=False)
    category_snapshot: Mapped[str] = mapped_column(String(100), nullable=False)
    credit_days_snapshot: Mapped[int] = mapped_column(Integer, nullable=False)
    no_of_bills: Mapped[int] = mapped_column(Integer, nullable=False)
    invoiced_amount: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    paid_amount: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    outstanding_amount: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    not_yet_due: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    overdue_1_30_days: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    overdue_31_60_days: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    overdue_61_90_days: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    overdue_90_plus_days: Mapped[Decimal] = mapped_column(
        Numeric(14, 2), nullable=False
    )

    vendor: Mapped["Vendor"] = relationship(
        back_populates="payable_snapshots",
        foreign_keys=[vendor_id],
        overlaps="payable_snapshots",
    )
    ingestion_batch: Mapped["IngestionBatch | None"] = relationship(
        back_populates="vendor_payable_snapshots",
        foreign_keys=[ingestion_batch_id],
        overlaps="vendor_payable_snapshots,vendor",
    )
