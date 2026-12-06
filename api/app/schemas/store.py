from datetime import datetime
from pydantic import BaseModel, Field, field_validator

from app.core.business_context import product_categories as _categories


class StoreCreate(BaseModel):
    name: str = Field(min_length=2, max_length=150)
    slug: str | None = Field(default=None, max_length=100)
    # What the store sells; the first is its main type. Optional for API
    # clients that predate it; the dashboard always asks.
    product_categories: list[str] = Field(default_factory=list, max_length=12)

    @field_validator("product_categories")
    @classmethod
    def known_categories(cls, value: list[str]) -> list[str]:
        return _categories(value)


class StoreUpdate(BaseModel):
    name: str = Field(min_length=2, max_length=150)
    is_active: bool = True
    # Omitted: unchanged.
    product_categories: list[str] | None = Field(default=None, max_length=12)

    @field_validator("product_categories")
    @classmethod
    def known_categories(cls, value: list[str] | None) -> list[str] | None:
        return None if value is None else _categories(value)


class StoreResponse(BaseModel):
    id: str
    name: str
    slug: str
    is_active: bool
    created_at: datetime
    order_count: int | None = None
    product_categories: list[str] = Field(default_factory=list)
