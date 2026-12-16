"""Core multi-tenant master models: tenants, batches, outlets, bank accounts, and channels."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .base import Base, TimestampMixin, UUIDPrimaryKeyMixin


class Tenant(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Restaurant organization/tenant sharing the multi-tenant database."""

    __tablename__ = "tenants"

    tenant_code: Mapped[str] = mapped_column(String(50), nullable=False, unique=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    base_currency: Mapped[str] = mapped_column(
        String(10), nullable=False, server_default="INR"
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default="true"
    )

    outlets: Mapped[list["Outlet"]] = relationship(back_populates="tenant")
    bank_accounts: Mapped[list["BankAccount"]] = relationship(back_populates="tenant")
    payment_channels: Mapped[list["PaymentChannel"]] = relationship(
        back_populates="tenant"
    )
    cash_handling_accounts: Mapped[list["CashHandlingAccount"]] = relationship(
        back_populates="tenant"
    )
    vendors: Mapped[list["Vendor"]] = relationship(back_populates="tenant")
    ingestion_batches: Mapped[list["IngestionBatch"]] = relationship(
        back_populates="tenant"
    )


class IngestionBatch(UUIDPrimaryKeyMixin, Base):
    """Provenance record for workbook/file imports and financial snapshots."""

    __tablename__ = "ingestion_batches"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_ingestion_batches_tenant_id_id"),
        Index("ix_ingestion_batches_tenant_imported_at", "tenant_id", "imported_at"),
    )

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("tenants.id", ondelete="RESTRICT"),
        nullable=False,
    )
    source_name: Mapped[str] = mapped_column(String(255), nullable=False)
    source_type: Mapped[str] = mapped_column(
        String(50), nullable=False, server_default="excel_workbook"
    )
    period_start: Mapped[date | None] = mapped_column(Date, nullable=True)
    period_end: Mapped[date | None] = mapped_column(Date, nullable=True)
    status: Mapped[str] = mapped_column(
        String(30), nullable=False, server_default="pending"
    )
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    imported_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    tenant: Mapped["Tenant"] = relationship(back_populates="ingestion_batches")
    vendor_payable_snapshots: Mapped[list["VendorPayableSnapshot"]] = relationship(
        back_populates="ingestion_batch"
    )


class Outlet(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Restaurant outlet or central kitchen/canteen master (Outlets sheet)."""

    __tablename__ = "outlets"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_outlets_tenant_id_id"),
        UniqueConstraint("tenant_id", "outlet_code", name="uq_outlets_tenant_code"),
        UniqueConstraint("tenant_id", "outlet_name", name="uq_outlets_tenant_name"),
        UniqueConstraint(
            "tenant_id", "swiggy_restaurant_id", name="uq_outlets_tenant_swiggy_id"
        ),
        UniqueConstraint(
            "tenant_id", "zomato_restaurant_id", name="uq_outlets_tenant_zomato_id"
        ),
        UniqueConstraint("tenant_id", "upi_mid", name="uq_outlets_tenant_upi_mid"),
        UniqueConstraint("tenant_id", "card_mid", name="uq_outlets_tenant_card_mid"),
        CheckConstraint("seats IS NULL OR seats >= 0", name="seats_non_negative"),
    )

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("tenants.id", ondelete="RESTRICT"),
        nullable=False,
    )
    outlet_code: Mapped[str] = mapped_column(String(30), nullable=False)
    outlet_name: Mapped[str] = mapped_column(String(120), nullable=False)
    address: Mapped[str] = mapped_column(Text, nullable=False)
    format: Mapped[str] = mapped_column(String(80), nullable=False)
    seats: Mapped[int | None] = mapped_column(Integer, nullable=True)
    swiggy_restaurant_id: Mapped[str | None] = mapped_column(String(50), nullable=True)
    zomato_restaurant_id: Mapped[str | None] = mapped_column(String(50), nullable=True)
    upi_mid: Mapped[str | None] = mapped_column(String(50), nullable=True)
    card_mid: Mapped[str | None] = mapped_column(String(50), nullable=True)
    outlet_manager: Mapped[str] = mapped_column(String(120), nullable=False)
    cashiers: Mapped[str | None] = mapped_column(Text, nullable=True)
    pos_system: Mapped[str | None] = mapped_column(String(60), nullable=True)
    is_central_kitchen: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default="false"
    )

    tenant: Mapped["Tenant"] = relationship(back_populates="outlets")
    daily_sales: Mapped[list["DailySale"]] = relationship(back_populates="outlet")
    catering_invoices: Mapped[list["CateringInvoice"]] = relationship(
        back_populates="outlet"
    )
    aggregator_payouts: Mapped[list["AggregatorPayout"]] = relationship(
        back_populates="outlet"
    )
    purchase_invoices: Mapped[list["PurchaseInvoice"]] = relationship(
        back_populates="outlet"
    )
    petty_cash_expenses: Mapped[list["PettyCashExpense"]] = relationship(
        back_populates="outlet"
    )
    cash_upi_variances: Mapped[list["CashUpiVariance"]] = relationship(
        back_populates="outlet"
    )
    cash_handling_accounts: Mapped[list["CashHandlingAccount"]] = relationship(
        back_populates="outlet",
        overlaps="cash_handling_accounts",
    )


class BankAccount(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Actual company bank accounts only (separated from payment channels)."""

    __tablename__ = "bank_accounts"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_bank_accounts_tenant_id_id"),
        UniqueConstraint(
            "tenant_id", "account_name", name="uq_bank_accounts_tenant_account_name"
        ),
    )

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("tenants.id", ondelete="RESTRICT"),
        nullable=False,
    )
    account_name: Mapped[str] = mapped_column(String(120), nullable=False)
    bank_name: Mapped[str] = mapped_column(String(120), nullable=False)
    branch: Mapped[str | None] = mapped_column(String(150), nullable=True)
    account_number_masked: Mapped[str | None] = mapped_column(String(50), nullable=True)
    ifsc_code: Mapped[str | None] = mapped_column(String(20), nullable=True)
    account_type: Mapped[str] = mapped_column(String(60), nullable=False)
    used_for: Mapped[str | None] = mapped_column(Text, nullable=True)
    opening_balance: Mapped[Decimal | None] = mapped_column(
        Numeric(14, 2), nullable=True
    )
    opening_balance_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default="true"
    )

    tenant: Mapped["Tenant"] = relationship(back_populates="bank_accounts")
    payment_channels: Mapped[list["PaymentChannel"]] = relationship(
        back_populates="settlement_bank_account",
        overlaps="payment_channels",
    )
    statement_transactions: Mapped[list["BankStatementTransaction"]] = relationship(
        back_populates="bank_account"
    )


class PaymentChannel(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Electronic collection/acquiring channels (UPI/QR, Card POS) settling to bank accounts.

    Collections via these channels are settled next day into bank_accounts;
    subsequent bank settlements must not be counted as separate revenue.
    """

    __tablename__ = "payment_channels"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_payment_channels_tenant_id_id"),
        UniqueConstraint(
            "tenant_id", "channel_name", name="uq_payment_channels_tenant_channel_name"
        ),
        ForeignKeyConstraint(
            ["tenant_id", "settlement_bank_account_id"],
            ["bank_accounts.tenant_id", "bank_accounts.id"],
            ondelete="RESTRICT",
            name="fk_payment_channels_tenant_settlement_bank",
        ),
        Index(
            "ix_payment_channels_tenant_settlement_bank",
            "tenant_id",
            "settlement_bank_account_id",
        ),
    )

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("tenants.id", ondelete="RESTRICT"),
        nullable=False,
    )
    settlement_bank_account_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), nullable=True
    )
    channel_name: Mapped[str] = mapped_column(String(120), nullable=False)
    provider_name: Mapped[str] = mapped_column(String(120), nullable=False)
    channel_type: Mapped[str] = mapped_column(String(60), nullable=False)
    settlement_cycle_notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_settlement_source: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default="true"
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default="true"
    )

    tenant: Mapped["Tenant"] = relationship(
        back_populates="payment_channels",
        overlaps="payment_channels",
    )
    settlement_bank_account: Mapped["BankAccount | None"] = relationship(
        back_populates="payment_channels",
        foreign_keys=[settlement_bank_account_id],
        overlaps="payment_channels",
    )
    cash_upi_variances: Mapped[list["CashUpiVariance"]] = relationship(
        back_populates="payment_channel",
        overlaps="cash_account,cash_upi_variances,outlet",
    )


class CashHandlingAccount(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Physical cash-counter location/account (e.g., Outlet cash), separate from bank_accounts."""

    __tablename__ = "cash_handling_accounts"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "id", name="uq_cash_handling_accounts_tenant_id_id"
        ),
        UniqueConstraint(
            "tenant_id",
            "account_name",
            "outlet_id",
            name="uq_cash_handling_accounts_tenant_name_outlet",
            postgresql_nulls_not_distinct=True,
        ),
        ForeignKeyConstraint(
            ["tenant_id", "outlet_id"],
            ["outlets.tenant_id", "outlets.id"],
            ondelete="RESTRICT",
            name="fk_cash_handling_accounts_tenant_outlet",
        ),
        Index("ix_cash_handling_accounts_tenant_outlet", "tenant_id", "outlet_id"),
    )

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("tenants.id", ondelete="RESTRICT"),
        nullable=False,
    )
    outlet_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), nullable=True
    )
    account_name: Mapped[str] = mapped_column(String(120), nullable=False)
    custodian_type: Mapped[str] = mapped_column(
        String(80), nullable=False, server_default="Cash counter"
    )
    location_scope: Mapped[str] = mapped_column(String(120), nullable=False)
    account_type: Mapped[str] = mapped_column(
        String(60), nullable=False, server_default="Cash in hand"
    )
    used_for: Mapped[str | None] = mapped_column(Text, nullable=True)
    opening_balance: Mapped[Decimal | None] = mapped_column(
        Numeric(14, 2), nullable=True
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default="true"
    )

    tenant: Mapped["Tenant"] = relationship(
        back_populates="cash_handling_accounts",
        overlaps="cash_handling_accounts",
    )
    outlet: Mapped["Outlet | None"] = relationship(
        back_populates="cash_handling_accounts",
        foreign_keys=[outlet_id],
        overlaps="cash_handling_accounts",
    )
    petty_cash_expenses: Mapped[list["PettyCashExpense"]] = relationship(
        back_populates="cash_account",
        overlaps="petty_cash_expenses",
    )
    cash_upi_variances: Mapped[list["CashUpiVariance"]] = relationship(
        back_populates="cash_account",
        overlaps="cash_upi_variances",
    )
