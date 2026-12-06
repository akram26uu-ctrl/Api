from fastapi import APIRouter, Depends, HTTPException, Response
import re

from pydantic import BaseModel, Field, field_validator, model_validator
from sqlalchemy.orm import Session

from app.api.dependencies import (
    SHARED_CONFIG_SCOPE_HEADER, get_database, require_api_scope, require_shared_config_write,
)
from app.core.config import settings
from app.models.api_key import ApiKey
from app.models.merchant import Merchant
from app.services.audit_service import AuditService

router = APIRouter(prefix="/confirmation-settings", tags=["Order Confirmation"])

_DECISIONS = ("allow", "review", "reject")
_ON_MAX = ("unreachable", "cancel")
_HHMM = re.compile(r"^(?:[01]\d|2[0-3]):[0-5]\d$")


class ConfirmationSettings(BaseModel):
    whatsapp_enabled: bool
    decisions: list[str]
    auto_update_status: bool
    # Manual-call rules (D6-D9). Optional so clients that only know the WhatsApp
    # fields keep working: an omitted field leaves the stored value untouched.
    max_attempts: int | None = Field(default=None, ge=1, le=10)
    retry_interval_minutes: int | None = Field(default=None, ge=15, le=1440)
    call_hours_start: str | None = None
    call_hours_end: str | None = None
    on_max_attempts: str | None = None

    @field_validator("call_hours_start", "call_hours_end")
    @classmethod
    def validate_hhmm(cls, value: str | None) -> str | None:
        if value is not None and not _HHMM.match(value):
            raise ValueError("must be HH:MM between 00:00 and 23:59")
        return value

    @field_validator("on_max_attempts")
    @classmethod
    def validate_on_max(cls, value: str | None) -> str | None:
        if value is not None and value not in _ON_MAX:
            raise ValueError("on_max_attempts must be one of: unreachable, cancel")
        return value

    @model_validator(mode="after")
    def validate_window(self):
        if self.call_hours_start and self.call_hours_end and self.call_hours_end <= self.call_hours_start:
            raise ValueError("call_hours_end must be later than call_hours_start")
        return self

    @field_validator("decisions")
    @classmethod
    def validate_decisions(cls, value: list[str]) -> list[str]:
        cleaned = {item.strip().lower() for item in value}
        if not cleaned or not cleaned <= set(_DECISIONS):
            raise ValueError("decisions must be a non-empty subset of: allow, review, reject")
        return [d for d in _DECISIONS if d in cleaned]


def _response(merchant: Merchant) -> dict:
    decisions = [d for d in _DECISIONS if d in (merchant.whatsapp_confirmation_decisions or "").split(",")]
    return {
        "whatsapp_enabled": merchant.whatsapp_confirmation_enabled,
        "decisions": decisions,
        "auto_update_status": merchant.whatsapp_auto_update_status,
        "max_attempts": merchant.confirmation_max_attempts or 4,
        "retry_interval_minutes": merchant.confirmation_retry_minutes or 120,
        "call_hours_start": merchant.confirmation_call_start or "08:00",
        "call_hours_end": merchant.confirmation_call_end or "21:00",
        "on_max_attempts": merchant.confirmation_on_max or "unreachable",
        "provider_configured": bool(settings.whatsapp_enabled),
        # Merchant-wide: the same settings apply to TEST and LIVE orders.
        "scope": "merchant",
    }


@router.get("")
def get_settings(response: Response, db: Session = Depends(get_database),
                 api_key: ApiKey = Depends(require_api_scope("orders:read"))):
    response.headers[SHARED_CONFIG_SCOPE_HEADER] = "merchant"
    return _response(db.get(Merchant, api_key.merchant_id))


@router.put("")
def update_settings(
    data: ConfirmationSettings,
    response: Response,
    db: Session = Depends(get_database),
    api_key: ApiKey = Depends(require_shared_config_write("orders:write")),
):
    response.headers[SHARED_CONFIG_SCOPE_HEADER] = "merchant"
    merchant = db.get(Merchant, api_key.merchant_id)
    merchant.whatsapp_confirmation_enabled = data.whatsapp_enabled
    merchant.whatsapp_confirmation_decisions = ",".join(data.decisions)
    merchant.whatsapp_auto_update_status = data.auto_update_status
    start = data.call_hours_start or merchant.confirmation_call_start or "08:00"
    end = data.call_hours_end or merchant.confirmation_call_end or "21:00"
    if end <= start:
        raise HTTPException(422, "call_hours_end must be later than call_hours_start")
    if data.max_attempts is not None:
        merchant.confirmation_max_attempts = data.max_attempts
    if data.retry_interval_minutes is not None:
        merchant.confirmation_retry_minutes = data.retry_interval_minutes
    merchant.confirmation_call_start = start
    merchant.confirmation_call_end = end
    if data.on_max_attempts is not None:
        merchant.confirmation_on_max = data.on_max_attempts
    AuditService(db).record(
        action="confirmation_settings.updated", resource_type="merchant", resource_id=merchant.id,
        merchant_id=merchant.id, api_key_id=api_key.id, environment=api_key.environment,
        metadata={"whatsapp_enabled": data.whatsapp_enabled, "decisions": data.decisions,
                  "auto_update_status": data.auto_update_status,
                  "max_attempts": merchant.confirmation_max_attempts,
                  "retry_interval_minutes": merchant.confirmation_retry_minutes,
                  "call_hours_start": merchant.confirmation_call_start,
                  "call_hours_end": merchant.confirmation_call_end,
                  "on_max_attempts": merchant.confirmation_on_max},
    )
    db.commit()
    db.refresh(merchant)
    return _response(merchant)
