from datetime import datetime
from decimal import Decimal
from uuid import UUID, uuid4

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    Enum as SqlEnum,
    ForeignKey,
    Index,
    JSON,
    Numeric,
    Integer,
    String,
    UniqueConstraint,
    false as sa_false,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base
from app.models.enums import OrderStatus


class Order(Base):
    __tablename__ = "orders"

    __table_args__ = (
        UniqueConstraint(
            "merchant_id",
            "environment",
            "external_order_id",
            "store_id",
            name="uq_order_merchant_environment_store_external_id",
        ),
        CheckConstraint(
            "environment IN ('live', 'test')",
            name="ck_order_environment",
        ),
        CheckConstraint(
            "data_origin IN ('real', 'test', 'synthetic', 'imported', 'manual')",
            name="ck_order_data_origin",
        ),
        Index("ix_orders_merchant_created_at", "merchant_id", "created_at"),
        Index("ix_orders_merchant_ip_created_at", "merchant_id", "ip_address", "created_at"),
        Index("ix_orders_queue", "merchant_id", "environment", "queue_state", "callback_at"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)

    merchant_id: Mapped[UUID] = mapped_column(
        ForeignKey("merchants.id"), nullable=False, index=True
    )
    store_id: Mapped[UUID | None] = mapped_column(ForeignKey("stores.id", ondelete="SET NULL"), nullable=True, index=True)
    api_key_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("api_keys.id", ondelete="SET NULL"), nullable=True, index=True
    )
    customer_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("customers.id", ondelete="SET NULL"), nullable=True, index=True
    )
    phone_identifier_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("phone_identifiers.id", ondelete="SET NULL"), nullable=True, index=True
    )
    device_identifier_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("device_identifiers.id", ondelete="SET NULL"), nullable=True, index=True
    )
    address_identifier_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("address_identifiers.id", ondelete="SET NULL"), nullable=True, index=True
    )

    external_order_id: Mapped[str] = mapped_column(String(255), nullable=False)
    environment: Mapped[str] = mapped_column(
        String(10), nullable=False, default="live", index=True
    )
    data_origin: Mapped[str] = mapped_column(
        String(20), nullable=False, default="real", index=True
    )
    status: Mapped[OrderStatus] = mapped_column(
        SqlEnum(
            OrderStatus,
            name="order_status",
            values_callable=lambda enum: [item.value for item in enum],
        ),
        nullable=False,
        default=OrderStatus.PENDING,
        index=True,
    )
    total_amount: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False, default="DZD")
    first_name: Mapped[str] = mapped_column(String(100), nullable=False)
    last_name: Mapped[str] = mapped_column(String(100), nullable=False)
    ip_address: Mapped[str | None] = mapped_column(String(45), nullable=True, index=True)
    user_agent: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    source: Mapped[str] = mapped_column(String(50), nullable=False, default="api", index=True)
    delivery_type: Mapped[str] = mapped_column(String(20), nullable=False, default="home", server_default="home")
    stop_desk_id: Mapped[str | None] = mapped_column(String(100), nullable=True)
    # The street exactly as the customer (or the agent) typed it; identity matching
    # keeps using the normalized AddressIdentifier. NULL on orders created before this column.
    address_text: Mapped[str | None] = mapped_column(String(500), nullable=True)
    identity_confidence: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    identity_match_reasons: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    queue_state: Mapped[str] = mapped_column(String(20), nullable=False, default="open", server_default="open")
    callback_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    attempt_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    last_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    assigned_to: Mapped[str | None] = mapped_column(String(64), nullable=True)
    claimed_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    claimed_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Display name of the claim holder, for "being handled by …" (D12).
    claimed_by_name: Mapped[str | None] = mapped_column(String(120), nullable=True)
    edited_after_scoring: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=sa_false())
    pending_upsell: Mapped[Decimal | None] = mapped_column(Numeric(12, 2), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), index=True
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    merchant: Mapped["Merchant"] = relationship(back_populates="orders")
    store: Mapped["Store | None"] = relationship(back_populates="orders")
    api_key: Mapped["ApiKey | None"] = relationship()
    customer: Mapped["Customer | None"] = relationship(back_populates="orders")
    phone_identifier: Mapped["PhoneIdentifier | None"] = relationship(back_populates="orders")
    device_identifier: Mapped["DeviceIdentifier | None"] = relationship(back_populates="orders")
    address_identifier: Mapped["AddressIdentifier | None"] = relationship(back_populates="orders")
    items: Mapped[list["OrderItem"]] = relationship(
        back_populates="order",
        cascade="all, delete-orphan",
        order_by="OrderItem.id",
    )
    risk_assessments: Mapped[list["RiskAssessment"]] = relationship(
        back_populates="order", cascade="all, delete-orphan"
    )
    outcome: Mapped["OrderOutcome | None"] = relationship(
        back_populates="order", uselist=False, cascade="all, delete-orphan"
    )
    idempotency_records: Mapped[list["IdempotencyRecord"]] = relationship(
        back_populates="order"
    )
