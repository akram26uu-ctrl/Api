"""Editing an order during confirmation (D14)."""
from decimal import Decimal
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.core.algeria_geo import canonical_wilaya_text
from app.core.dz_input import to_cents
from app.schemas.order import OrderListResponse, validate_dz_phone


class OrderItemEdit(BaseModel):
    """One product line change.

    - ``id`` + ``remove`` deletes the line;
    - ``id`` + ``quantity`` / ``unit_price`` changes it (omitted values stay);
    - no ``id`` + ``product_id`` adds a catalogue product (``unit_price`` required:
      the catalogue keeps no price)."""
    model_config = ConfigDict(extra="forbid")

    id: UUID | None = None
    product_id: UUID | None = None
    quantity: int | None = Field(default=None, ge=1, le=10000)
    unit_price: Decimal | None = Field(default=None, gt=0, max_digits=12, decimal_places=2)
    remove: bool = False

    @field_validator("unit_price", mode="before")
    @classmethod
    def parse_unit_price(cls, value):
        return to_cents(value) if value is not None else None

    @model_validator(mode="after")
    def _target(self):
        if self.id is None and self.product_id is None:
            raise ValueError("Each item needs the line id or a catalogue product_id")
        if self.id is None and self.remove:
            raise ValueError("Only an existing line can be removed")
        return self


class OrderEdit(BaseModel):
    """Every field is optional; only the fields sent are changed."""
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    first_name: str | None = Field(default=None, min_length=1, max_length=100)
    last_name: str | None = Field(default=None, min_length=1, max_length=100)
    phone: str | None = Field(default=None, min_length=9, max_length=32)
    wilaya: str | None = Field(default=None, min_length=1, max_length=100)
    commune: str | None = Field(default=None, min_length=1, max_length=100)
    address: str | None = Field(default=None, min_length=1, max_length=500)
    delivery_type: Literal["home", "stop_desk"] | None = None
    stop_desk_id: str | None = Field(default=None, max_length=100)
    total_amount: Decimal | None = Field(default=None, gt=0, max_digits=12, decimal_places=2)
    items: list[OrderItemEdit] | None = Field(default=None, max_length=100)

    @field_validator("phone")
    @classmethod
    def _phone(cls, value: str | None) -> str | None:
        return validate_dz_phone(value) if value is not None else None

    @field_validator("wilaya")
    @classmethod
    def _wilaya(cls, value: str | None) -> str | None:
        return canonical_wilaya_text(value) if value is not None else None

    @field_validator("total_amount", mode="before")
    @classmethod
    def _total(cls, value):
        return to_cents(value) if value is not None else None


class OrderEditResponse(OrderListResponse):
    # "phone_blocked": the new phone is on the merchant's block list; the order was
    # sent back to the confirmation queue for review (no re-scoring, D15).
    flags: list[str] = Field(default_factory=list)
