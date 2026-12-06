from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, String, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class PhoneListEntry(Base):
    """A merchant's own decision about one phone number.

    ``block``: every order from this phone is rejected (score raised to the
    maximum). ``trust``: every order from this phone is allowed (score brought
    to 0). Merchant-wide like the risk profile, so it applies to every store
    and to TEST and LIVE; a phone sits in at most one list.
    """

    __tablename__ = "phone_list_entries"
    __table_args__ = (
        UniqueConstraint("merchant_id", "phone", name="uq_phone_list_entries_merchant_phone"),
        CheckConstraint("list_type IN ('block', 'trust')", name="ck_phone_list_entries_list_type"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    merchant_id: Mapped[UUID] = mapped_column(
        ForeignKey("merchants.id", ondelete="CASCADE"), nullable=False,
    )
    phone: Mapped[str] = mapped_column(String(20), nullable=False)
    list_type: Mapped[str] = mapped_column(String(10), nullable=False)
    note: Mapped[str | None] = mapped_column(String(200), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now(),
    )
