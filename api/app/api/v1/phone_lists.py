"""Merchant phone block/trust lists.

A blocked phone's orders are rejected, a trusted phone's orders are allowed,
each with an explained risk signal. Merchant-wide like the risk profile: reads
need ``risk_profile:read``, writes ``risk_profile:write`` from a LIVE key.
"""
from datetime import datetime
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from pydantic import BaseModel, Field, field_validator
from sqlalchemy.orm import Session

from app.api.dependencies import (
    SHARED_CONFIG_SCOPE_HEADER,
    get_database,
    require_api_scope,
    require_shared_config_write,
)
from app.core.dz_input import normalize_dz_phone
from app.models.api_key import ApiKey
from app.models.phone_list_entry import PhoneListEntry
from app.services.audit_service import AuditService

router = APIRouter(prefix="/phone-lists", tags=["Phone lists"])

ListType = Literal["block", "trust"]
MAX_ENTRIES_PER_MERCHANT = 5000


class PhoneListEntryCreate(BaseModel):
    phone: str = Field(min_length=3, max_length=30)
    list_type: ListType
    note: str | None = Field(default=None, max_length=200)

    @field_validator("phone")
    @classmethod
    def local_phone(cls, value: str) -> str:
        if any(ch.isalpha() for ch in value):
            raise ValueError("Phone number must contain only digits")
        phone = normalize_dz_phone(value)
        if len(phone) != 10 or not phone.startswith("0") or phone.startswith("00"):
            raise ValueError("Invalid Algerian phone number")
        return phone

    @field_validator("note")
    @classmethod
    def trimmed_note(cls, value: str | None) -> str | None:
        value = (value or "").strip()
        return value or None


class PhoneListEntryResponse(BaseModel):
    id: str
    phone: str
    list_type: ListType
    note: str | None
    created_at: datetime
    updated_at: datetime


class PhoneListPage(BaseModel):
    data: list[PhoneListEntryResponse]
    total: int


def _to_response(entry: PhoneListEntry) -> PhoneListEntryResponse:
    return PhoneListEntryResponse(
        id=str(entry.id), phone=entry.phone, list_type=entry.list_type, note=entry.note,
        created_at=entry.created_at, updated_at=entry.updated_at,
    )


def _masked(phone: str) -> str:
    # Audit logs keep enough to recognise the number, not the number itself.
    return "******" + phone[-4:]


@router.get("", response_model=PhoneListPage)
def list_phone_entries(
    response: Response,
    list_type: ListType | None = Query(default=None),
    search: str | None = Query(default=None, max_length=30),
    limit: int = Query(default=100, ge=1, le=500),
    db: Session = Depends(get_database),
    api_key: ApiKey = Depends(require_api_scope("risk_profile:read")),
):
    query = db.query(PhoneListEntry).filter(PhoneListEntry.merchant_id == api_key.merchant_id)
    if list_type:
        query = query.filter(PhoneListEntry.list_type == list_type)
    if search and search.strip():
        digits = normalize_dz_phone(search.strip())
        if digits:
            query = query.filter(PhoneListEntry.phone.like(f"%{digits}%"))
    total = query.count()
    entries = query.order_by(PhoneListEntry.created_at.desc()).limit(limit).all()
    response.headers[SHARED_CONFIG_SCOPE_HEADER] = "merchant"
    return PhoneListPage(data=[_to_response(entry) for entry in entries], total=total)


@router.get("/lookup", response_model=PhoneListEntryResponse | None)
def lookup_phone_entry(
    phone: str = Query(min_length=3, max_length=30),
    db: Session = Depends(get_database),
    api_key: ApiKey = Depends(require_api_scope("risk_profile:read")),
):
    """The entry for one exact phone, or null; used by the order drawer."""
    normalized = normalize_dz_phone(phone)
    entry = db.query(PhoneListEntry).filter(
        PhoneListEntry.merchant_id == api_key.merchant_id, PhoneListEntry.phone == normalized,
    ).first()
    return _to_response(entry) if entry else None


@router.post("", response_model=PhoneListEntryResponse, status_code=status.HTTP_201_CREATED)
def upsert_phone_entry(
    data: PhoneListEntryCreate,
    response: Response,
    db: Session = Depends(get_database),
    api_key: ApiKey = Depends(require_shared_config_write("risk_profile:write")),
):
    """Add a phone to a list, or move it to the other list (a phone is in one list at most).
    Applies to orders scored from now on; existing orders keep their decision."""
    entry = db.query(PhoneListEntry).filter(
        PhoneListEntry.merchant_id == api_key.merchant_id, PhoneListEntry.phone == data.phone,
    ).first()
    previous = entry.list_type if entry else None
    if entry is None:
        count = db.query(PhoneListEntry).filter(PhoneListEntry.merchant_id == api_key.merchant_id).count()
        if count >= MAX_ENTRIES_PER_MERCHANT:
            raise HTTPException(409, "phone_list_full")
        entry = PhoneListEntry(merchant_id=api_key.merchant_id, phone=data.phone, list_type=data.list_type, note=data.note)
        db.add(entry)
    else:
        entry.list_type = data.list_type
        entry.note = data.note
        response.status_code = status.HTTP_200_OK
    db.flush()
    AuditService(db).record(
        action="phone_list.upserted", resource_type="phone_list_entry", resource_id=entry.id,
        merchant_id=api_key.merchant_id, api_key_id=api_key.id, environment=api_key.environment,
        metadata={"phone": _masked(entry.phone), "list_type": entry.list_type, "previous_list_type": previous, "scope": "merchant"},
    )
    db.commit()
    db.refresh(entry)
    response.headers[SHARED_CONFIG_SCOPE_HEADER] = "merchant"
    return _to_response(entry)


@router.delete("/{entry_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_phone_entry(
    entry_id: str,
    db: Session = Depends(get_database),
    api_key: ApiKey = Depends(require_shared_config_write("risk_profile:write")),
):
    try:
        parsed = UUID(entry_id)
    except ValueError as exc:
        raise HTTPException(404, "Phone list entry not found") from exc
    entry = db.query(PhoneListEntry).filter(
        PhoneListEntry.id == parsed, PhoneListEntry.merchant_id == api_key.merchant_id,
    ).first()
    if entry is None:
        raise HTTPException(404, "Phone list entry not found")
    AuditService(db).record(
        action="phone_list.removed", resource_type="phone_list_entry", resource_id=entry.id,
        merchant_id=api_key.merchant_id, api_key_id=api_key.id, environment=api_key.environment,
        metadata={"phone": _masked(entry.phone), "list_type": entry.list_type, "scope": "merchant"},
    )
    db.delete(entry)
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
