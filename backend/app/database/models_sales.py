"""Sales, catering receivables, and aggregator settlement ORM models."""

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


class DailySale(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """POS daily sales by outlet and channel (Daily sales sheet)."""

    __tablename__ = "daily_sales"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "outlet_id",
            "sale_date",
            "channel",
            name="uq_daily_sales_tenant_outlet_date_channel",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "outlet_id"],
            ["outlets.tenant_id", "outlets.id"],
            ondelete="RESTRICT",
            name="fk_daily_sales_tenant_outlet",
        ),
        CheckConstraint("orders_count >= 0", name="orders_count_non_negative"),
        Index("ix_daily_sales_tenant_sale_date", "tenant_id", "sale_date"),
        Index("ix_daily_sales_tenant_channel", "tenant_id", "channel"),
    )

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("tenants.id", ondelete="RESTRICT"),
        nullable=False,
    )
    outlet_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    sale_date: Mapped[date] = mapped_column(Date, nullable=False)
    day_of_week: Mapped[str] = mapped_column(String(10), nullable=False)
    sales_month: Mapped[str] = mapped_column(String(20), nullable=False)
    channel: Mapped[str] = mapped_column(String(40), nullable=False)
    orders_count: Mapped[int] = mapped_column(Integer, nullable=False)
    gross_sales: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    discounts: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    loyalty_redeemed: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    net_sales: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    gst_at_5_percent: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    total_billed: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    cash_amount: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    upi_amount: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    card_amount: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    collected_by_aggregator_on_credit: Mapped[Decimal] = mapped_column(
        Numeric(14, 2), nullable=False
    )
    aggregator_commission: Mapped[Decimal] = mapped_column(
        Numeric(14, 2), nullable=False
    )
    gst_on_commission: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    penalties: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)

    outlet: Mapped["Outlet"] = relationship(
        back_populates="daily_sales",
        foreign_keys=[outlet_id],
        overlaps="daily_sales",
    )


class CateringInvoice(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Corporate and event catering invoices (Catering invoices sheet)."""

    __tablename__ = "catering_invoices"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "invoice_no", name="uq_catering_invoices_tenant_invoice_no"
        ),
        ForeignKeyConstraint(
            ["tenant_id", "outlet_id"],
            ["outlets.tenant_id", "outlets.id"],
            ondelete="RESTRICT",
            name="fk_catering_invoices_tenant_outlet",
        ),
        CheckConstraint("pax > 0", name="pax_positive"),
        CheckConstraint("credit_days >= 0", name="credit_days_non_negative"),
        Index("ix_catering_invoices_tenant_outlet", "tenant_id", "outlet_id"),
        Index("ix_catering_invoices_tenant_status", "tenant_id", "status"),
        Index("ix_catering_invoices_tenant_due_date", "tenant_id", "due_date"),
    )

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("tenants.id", ondelete="RESTRICT"),
        nullable=False,
    )
    outlet_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    invoice_no: Mapped[str] = mapped_column(String(60), nullable=False)
    invoice_date: Mapped[date] = mapped_column(Date, nullable=False)
    event_date: Mapped[date] = mapped_column(Date, nullable=False)
    client_name: Mapped[str] = mapped_column(String(200), nullable=False)
    billed_by_outlet_label: Mapped[str] = mapped_column(String(120), nullable=False)
    pax: Mapped[int] = mapped_column(Integer, nullable=False)
    rate_per_plate: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    gross_amount: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    discount_amount: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    net_amount: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    gst_at_5_percent: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    invoice_total: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    credit_days: Mapped[int] = mapped_column(Integer, nullable=False)
    due_date: Mapped[date] = mapped_column(Date, nullable=False)
    amount_received: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    received_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    balance: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    status: Mapped[str] = mapped_column(String(40), nullable=False)

    outlet: Mapped["Outlet"] = relationship(
        back_populates="catering_invoices",
        foreign_keys=[outlet_id],
        overlaps="catering_invoices",
    )


class AggregatorPayout(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Weekly Swiggy/Zomato settlement statements (Aggregator payouts sheet)."""

    __tablename__ = "aggregator_payouts"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "settlement_id",
            name="uq_aggregator_payouts_tenant_settlement_id",
        ),
        UniqueConstraint(
            "tenant_id",
            "aggregator",
            "restaurant_id",
            "period_from",
            "period_to",
            name="uq_aggregator_payouts_tenant_period",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "outlet_id"],
            ["outlets.tenant_id", "outlets.id"],
            ondelete="RESTRICT",
            name="fk_aggregator_payouts_tenant_outlet",
        ),
        CheckConstraint("orders_count >= 0", name="orders_count_non_negative"),
        Index("ix_aggregator_payouts_tenant_outlet", "tenant_id", "outlet_id"),
        Index("ix_aggregator_payouts_tenant_payout_date", "tenant_id", "payout_date"),
        Index("ix_aggregator_payouts_tenant_status", "tenant_id", "status"),
        Index("ix_aggregator_payouts_tenant_utr", "tenant_id", "utr"),
    )

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("tenants.id", ondelete="RESTRICT"),
        nullable=False,
    )
    outlet_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    settlement_id: Mapped[str] = mapped_column(String(80), nullable=False)
    aggregator: Mapped[str] = mapped_column(String(40), nullable=False)
    restaurant_id: Mapped[str] = mapped_column(String(50), nullable=False)
    period_from: Mapped[date] = mapped_column(Date, nullable=False)
    period_to: Mapped[date] = mapped_column(Date, nullable=False)
    orders_count: Mapped[int] = mapped_column(Integer, nullable=False)
    net_order_value: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    commission: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    gst_on_commission_18_percent: Mapped[Decimal] = mapped_column(
        Numeric(14, 2), nullable=False
    )
    penalties: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    ads_promotions: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    tds_194_o: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    payout_expected: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    payout_date: Mapped[date] = mapped_column(Date, nullable=False)
    amount_received: Mapped[Decimal | None] = mapped_column(
        Numeric(14, 2), nullable=True
    )
    utr: Mapped[str | None] = mapped_column(String(80), nullable=True)
    difference: Mapped[Decimal | None] = mapped_column(Numeric(14, 2), nullable=True)
    status: Mapped[str] = mapped_column(String(50), nullable=False)
    remarks: Mapped[str | None] = mapped_column(Text, nullable=True)

    outlet: Mapped["Outlet"] = relationship(
        back_populates="aggregator_payouts",
        foreign_keys=[outlet_id],
        overlaps="aggregator_payouts",
    )
