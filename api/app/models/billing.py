from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import Boolean, DateTime, ForeignKey, Index, Integer, JSON, String, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class BillingPayment(Base):
    """One Chargily checkout for a plan or a credit pack.

    The amount and what it buys are frozen here when the checkout is created;
    the webhook fulfils exactly this row, once.
    """

    __tablename__ = "billing_payments"
    __table_args__ = (
        Index("ix_billing_payments_merchant_created_at", "merchant_id", "created_at"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    merchant_id: Mapped[UUID] = mapped_column(
        ForeignKey("merchants.id", ondelete="CASCADE"), nullable=False, index=True)
    kind: Mapped[str] = mapped_column(String(20), nullable=False)  # subscription | credits
    product_code: Mapped[str] = mapped_column(String(50), nullable=False)  # plan or pack code
    interval: Mapped[str | None] = mapped_column(String(10), nullable=True)  # month | year (plans)
    orders_granted: Mapped[int] = mapped_column(Integer, nullable=False)  # per month for plans, total for packs
    amount_dzd: Mapped[int] = mapped_column(Integer, nullable=False)
    # pending -> paid | failed | canceled
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="pending", server_default="pending", index=True)
    payment_method: Mapped[str] = mapped_column(String(20), nullable=False)
    livemode: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    chargily_checkout_id: Mapped[str | None] = mapped_column(String(100), nullable=True, unique=True)
    checkout_url: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    chargily_fees_dzd: Mapped[int | None] = mapped_column(Integer, nullable=True)
    last_event_id: Mapped[str | None] = mapped_column(String(100), nullable=True)
    error: Mapped[str | None] = mapped_column(String(255), nullable=True)
    # Plan payments: the period this payment covers once fulfilled.
    period_start: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    period_end: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    paid_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    metadata_json: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())


class CreditLot(Base):
    """Prepaid live-order credits from one paid pack; spent oldest-expiring first."""

    __tablename__ = "credit_lots"
    __table_args__ = (
        Index("ix_credit_lots_merchant_expires_at", "merchant_id", "expires_at"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    merchant_id: Mapped[UUID] = mapped_column(
        ForeignKey("merchants.id", ondelete="CASCADE"), nullable=False, index=True)
    payment_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("billing_payments.id", ondelete="SET NULL"), nullable=True, unique=True)
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    remaining: Mapped[int] = mapped_column(Integer, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
