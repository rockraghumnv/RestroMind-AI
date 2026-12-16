"""Treasury, outlet cash-handling, petty cash, variance, and bank statement models."""

from __future__ import annotations

import uuid
from datetime import date
from decimal import Decimal

from sqlalchemy import (
    Boolean,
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
    text,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .base import Base, TimestampMixin, UUIDPrimaryKeyMixin


class PettyCashExpense(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Small cash counter purchases made at outlets (Petty cash sheet)."""

    __tablename__ = "petty_cash_expenses"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "outlet_id"],
            ["outlets.tenant_id", "outlets.id"],
            ondelete="RESTRICT",
            name="fk_petty_cash_expenses_tenant_outlet",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "cash_account_id"],
            ["cash_handling_accounts.tenant_id", "cash_handling_accounts.id"],
            ondelete="RESTRICT",
            name="fk_petty_cash_expenses_tenant_cash_account",
        ),
        CheckConstraint("amount >= 0", name="amount_non_negative"),
        Index(
            "ix_petty_cash_expenses_tenant_outlet_date",
            "tenant_id",
            "outlet_id",
            "expense_date",
        ),
        Index(
            "ix_petty_cash_expenses_tenant_date",
            "tenant_id",
            "expense_date",
        ),
        Index(
            "ix_petty_cash_expenses_tenant_cash_account",
            "tenant_id",
            "cash_account_id",
        ),
    )

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("tenants.id", ondelete="RESTRICT"),
        nullable=False,
    )
    outlet_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    cash_account_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), nullable=True
    )
    expense_date: Mapped[date] = mapped_column(Date, nullable=False)
    outlet_name_label: Mapped[str] = mapped_column(String(120), nullable=False)
    item: Mapped[str] = mapped_column(String(200), nullable=False)
    paid_to: Mapped[str | None] = mapped_column(String(200), nullable=True)
    amount: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    bill_available: Mapped[bool] = mapped_column(Boolean, nullable=False)
    paid_by_cashier: Mapped[str] = mapped_column(String(120), nullable=False)

    outlet: Mapped["Outlet"] = relationship(
        back_populates="petty_cash_expenses",
        foreign_keys=[outlet_id],
        overlaps="petty_cash_expenses",
    )
    cash_account: Mapped["CashHandlingAccount | None"] = relationship(
        back_populates="petty_cash_expenses",
        foreign_keys=[cash_account_id],
        overlaps="petty_cash_expenses,outlet",
    )


class CashUpiVariance(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Closing cash count & UPI payment-app variance against POS (Cash-UPI variance sheet)."""

    __tablename__ = "cash_upi_variances"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "outlet_id",
            "variance_date",
            name="uq_cash_upi_variances_tenant_outlet_date",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "outlet_id"],
            ["outlets.tenant_id", "outlets.id"],
            ondelete="RESTRICT",
            name="fk_cash_upi_variances_tenant_outlet",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "cash_account_id"],
            ["cash_handling_accounts.tenant_id", "cash_handling_accounts.id"],
            ondelete="RESTRICT",
            name="fk_cash_upi_variances_tenant_cash_account",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "payment_channel_id"],
            ["payment_channels.tenant_id", "payment_channels.id"],
            ondelete="RESTRICT",
            name="fk_cash_upi_variances_tenant_payment_channel",
        ),
        Index("ix_cash_upi_variances_tenant_date", "tenant_id", "variance_date"),
        Index(
            "ix_cash_upi_variances_tenant_cash_account",
            "tenant_id",
            "cash_account_id",
        ),
        Index(
            "ix_cash_upi_variances_tenant_payment_channel",
            "tenant_id",
            "payment_channel_id",
        ),
    )

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("tenants.id", ondelete="RESTRICT"),
        nullable=False,
    )
    outlet_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    cash_account_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), nullable=True
    )
    payment_channel_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), nullable=True
    )
    variance_date: Mapped[date] = mapped_column(Date, nullable=False)
    outlet_name_label: Mapped[str] = mapped_column(String(120), nullable=False)
    cashier: Mapped[str] = mapped_column(String(120), nullable=False)
    cash_as_per_pos: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    upi_as_per_pos: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    cash_counted_at_closing: Mapped[Decimal] = mapped_column(
        Numeric(14, 2), nullable=False
    )
    upi_as_per_payment_app_report: Mapped[Decimal] = mapped_column(
        Numeric(14, 2), nullable=False
    )
    cash_difference: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    upi_difference: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    net_difference: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    cashier_remarks: Mapped[str | None] = mapped_column(Text, nullable=True)

    outlet: Mapped["Outlet"] = relationship(
        back_populates="cash_upi_variances",
        foreign_keys=[outlet_id],
        overlaps="cash_upi_variances",
    )
    cash_account: Mapped["CashHandlingAccount | None"] = relationship(
        back_populates="cash_upi_variances",
        foreign_keys=[cash_account_id],
        overlaps="cash_upi_variances,outlet",
    )
    payment_channel: Mapped["PaymentChannel | None"] = relationship(
        back_populates="cash_upi_variances",
        foreign_keys=[payment_channel_id],
        overlaps="cash_upi_variances,outlet,cash_account",
    )


class BankStatementTransaction(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Bank statement ledger lines linked strictly to actual bank_accounts."""

    __tablename__ = "bank_statement_transactions"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "bank_account_id"],
            ["bank_accounts.tenant_id", "bank_accounts.id"],
            ondelete="RESTRICT",
            name="fk_bank_statement_transactions_tenant_bank_account",
        ),
        CheckConstraint(
            "NOT (withdrawal_dr IS NOT NULL AND deposit_cr IS NOT NULL)",
            name="not_both_dr_and_cr",
        ),
        Index(
            "ix_bank_statement_transactions_tenant_bank_txn_date",
            "tenant_id",
            "bank_account_id",
            "txn_date",
        ),
        Index(
            "uq_bank_statement_transactions_tenant_bank_ref_not_null",
            "tenant_id",
            "bank_account_id",
            "ref_no",
            unique=True,
            postgresql_where=text("ref_no IS NOT NULL"),
        ),
        Index(
            "ix_bank_statement_transactions_tenant_ref_no",
            "tenant_id",
            "ref_no",
            postgresql_where=text("ref_no IS NOT NULL"),
        ),
    )

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("tenants.id", ondelete="RESTRICT"),
        nullable=False,
    )
    bank_account_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), nullable=False
    )
    txn_date: Mapped[date] = mapped_column(Date, nullable=False)
    value_date: Mapped[date] = mapped_column(Date, nullable=False)
    narration: Mapped[str] = mapped_column(Text, nullable=False)
    ref_no: Mapped[str | None] = mapped_column(String(100), nullable=True)
    withdrawal_dr: Mapped[Decimal | None] = mapped_column(Numeric(14, 2), nullable=True)
    deposit_cr: Mapped[Decimal | None] = mapped_column(Numeric(14, 2), nullable=True)
    balance: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    is_opening_balance: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default="false"
    )
    line_sequence: Mapped[int | None] = mapped_column(Integer, nullable=True)

    bank_account: Mapped["BankAccount"] = relationship(
        back_populates="statement_transactions",
        foreign_keys=[bank_account_id],
        overlaps="statement_transactions",
    )
