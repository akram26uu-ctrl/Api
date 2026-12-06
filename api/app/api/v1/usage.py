import math
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.api.dependencies import get_database, require_api_scope
from app.models.api_key import ApiKey
from app.models.store_order_backlog import StoreOrderBacklog
from app.services.usage_service import get_live_usage

router = APIRouter(prefix="/usage", tags=["Usage"])


@router.get("")
def get_usage(
    db: Session = Depends(get_database),
    api_key: ApiKey = Depends(require_api_scope("metrics:read")),
):
    if api_key.environment != "live":
        raise HTTPException(403, "Usage is available only for live traffic")
    merchant = api_key.merchant
    if merchant is None:
        raise HTTPException(401, "Invalid or inactive API key")
    usage = get_live_usage(db, merchant)
    # Days left until the quota resets (rounded up), not the length of the period.
    period_end = usage["period_end"]
    if period_end.tzinfo is None:
        period_end = period_end.replace(tzinfo=timezone.utc)
    remaining = (period_end - datetime.now(timezone.utc)).total_seconds() / 86400
    waiting = db.query(StoreOrderBacklog).filter(
        StoreOrderBacklog.merchant_id == merchant.id,
        StoreOrderBacklog.resolved_at.is_(None),
        StoreOrderBacklog.reason == "usage_quota_exceeded",
    ).count()
    return {
        **usage,
        "rate_limit_per_min": usage["rate_limit_per_min"],
        "billing_cycle_resets_in_days": max(0, math.ceil(remaining)),
        "orders_waiting_for_quota": waiting,
        "source": "live",
    }
