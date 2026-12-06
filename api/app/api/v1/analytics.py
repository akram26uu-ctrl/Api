"""Store analytics report: one endpoint, sections selectable, filters shared by all."""
from datetime import date
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.api.dependencies import get_database, require_api_scope
from app.api.store_scope import requested_store_id
from app.models.api_key import ApiKey
from app.models.carrier_account import CarrierAccount
from app.models.enums import OrderStatus
from app.services.analytics_service import (
    DEFAULT_TIMEZONE, PRESETS, SECTIONS, AnalyticsInputError, AnalyticsScope, AnalyticsService,
    choose_granularity, resolve_period,
)

router = APIRouter(prefix="/analytics", tags=["Analytics"])


@router.get("/report")
def get_analytics_report(
    sections: str = Query(default="overview", max_length=200,
                          description="Comma-separated: " + ",".join(SECTIONS) + " (or 'all')"),
    preset: str = Query(default="last_30_days", description="|".join(PRESETS)),
    date_from: date | None = Query(default=None, alias="from"),
    date_to: date | None = Query(default=None, alias="to"),
    tz: str = Query(default=DEFAULT_TIMEZONE, max_length=64),
    granularity: str | None = Query(default=None, pattern="^(auto|hour|day|week|month)$"),
    store_id: str | None = Query(default=None),
    status: str | None = Query(default=None),
    source: str | None = Query(default=None, max_length=50),
    risk_decision: str | None = Query(default=None, pattern="^(allow|review|reject|not_evaluated)$"),
    carrier_account_id: UUID | None = Query(default=None),
    product: str | None = Query(default=None, max_length=255),
    db: Session = Depends(get_database),
    api_key: ApiKey = Depends(require_api_scope("orders:read")),
):
    """Merchant/environment/store-scoped analytics.

    The API key fixes the merchant and the TEST/LIVE environment; a store-bound
    key is restricted to its store. Without ``store_id`` an unbound key reports
    across the merchant's stores (still one environment).
    """
    requested = {part.strip() for part in sections.split(",") if part.strip()}
    if "all" in requested:
        requested = set(SECTIONS)
    unknown = requested - set(SECTIONS)
    if unknown or not requested:
        raise HTTPException(422, f"Unknown analytics section: {', '.join(sorted(unknown)) or 'none'}")

    try:
        start, end, zone = resolve_period(preset, date_from, date_to, tz)
    except AnalyticsInputError as exc:
        raise HTTPException(422, str(exc)) from exc

    selected_store = requested_store_id(db, api_key, store_id)
    order_status = None
    if status:
        try:
            order_status = OrderStatus(status.lower())
        except ValueError as exc:
            raise HTTPException(422, "Invalid status filter") from exc
    if carrier_account_id is not None:
        owned = db.query(CarrierAccount.id).filter(
            CarrierAccount.id == carrier_account_id, CarrierAccount.merchant_id == api_key.merchant_id,
            CarrierAccount.environment == api_key.environment).first()
        if owned is None:
            raise HTTPException(404, "Carrier account not found")

    scope = AnalyticsScope(
        merchant_id=api_key.merchant_id,
        environment=api_key.environment,
        store_id=selected_store,
        start=start,
        end=end,
        tz=zone,
        granularity=choose_granularity(None if granularity in (None, "auto") else granularity, start, end),
        status=order_status,
        source=source.strip() if source and source.strip() else None,
        risk_decision=risk_decision,
        carrier_account_id=carrier_account_id,
        product=product.strip().lower() if product and product.strip() else None,
    )
    return AnalyticsService(db, scope).report(requested)
