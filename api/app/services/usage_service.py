from __future__ import annotations

import math
from datetime import datetime, timezone
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.models.merchant import Merchant
from app.models.order import Order
from app.core.config import settings


def current_cycle_start(now: datetime | None = None) -> datetime:
    value = now or datetime.now(timezone.utc)
    return value.replace(day=1, hour=0, minute=0, second=0, microsecond=0)


def next_cycle_start(start: datetime) -> datetime:
    if start.month == 12:
        return start.replace(year=start.year + 1, month=1)
    return start.replace(month=start.month + 1)


def get_live_usage(db: Session, merchant: Merchant) -> dict:
    now = datetime.now(timezone.utc)
    cycle_start = current_cycle_start(now)
    if merchant.quota_period_start.tzinfo is None:
        merchant.quota_period_start = merchant.quota_period_start.replace(tzinfo=timezone.utc)

    if merchant.quota_period_start < cycle_start:
        merchant.quota_period_start = cycle_start
        db.flush()

    query = db.query(func.count(Order.id)).filter(
        Order.merchant_id == merchant.id,
        Order.environment == "live",
        Order.created_at >= merchant.quota_period_start,
    )
    used = int(query.scalar() or 0)
    limit = max(0, int(merchant.monthly_order_limit))
    remaining = max(0, limit - used)
    percent = round((used / limit) * 100, 1) if limit else 100.0
    return {
        "rate_limit_per_min": settings.live_requests_per_minute,
        "plan_code": merchant.plan_code,
        "plan_name": "Free",
        "beta_access": bool(merchant.beta_access),
        "period_start": merchant.quota_period_start,
        "period_end": next_cycle_start(merchant.quota_period_start),
        "evaluations_used": used,
        "evaluations_limit": limit,
        "evaluations_remaining": remaining,
        "percent_used": min(100.0, percent),
    }


def live_quota_exhausted(db: Session, merchant_id) -> bool:
    """Lock-free pre-check; enforce_live_quota stays the authoritative gate."""
    merchant = db.get(Merchant, merchant_id)
    if merchant is None:
        return False
    limit = max(0, int(merchant.monthly_order_limit))
    if not limit:
        return False
    # Same period as get_live_usage, computed without writing the rollover.
    period_start = merchant.quota_period_start
    if period_start.tzinfo is None:
        period_start = period_start.replace(tzinfo=timezone.utc)
    period_start = max(period_start, current_cycle_start())
    used = db.query(func.count(Order.id)).filter(
        Order.merchant_id == merchant.id,
        Order.environment == "live",
        Order.created_at >= period_start,
    ).scalar() or 0
    return int(used) >= limit


def enforce_live_quota(db: Session, merchant_id) -> dict:
    merchant = (
        db.query(Merchant)
        .filter(Merchant.id == merchant_id)
        .with_for_update()
        .one()
    )
    usage = get_live_usage(db, merchant)
    # The quota used to be advisory only (a warning flag was set but order
    # creation continued), so monthly_order_limit was never enforced. Raise so
    # OrderService surfaces HTTP 429 to the caller.
    if usage["evaluations_limit"] and usage["evaluations_used"] >= usage["evaluations_limit"]:
        usage["quota_exceeded_warning"] = True
        raise ValueError("usage_quota_exceeded")
    _quota_alerts(db, merchant, usage)
    return usage


QUOTA_WARNING_RATIO = 0.8


def _quota_alerts(db: Session, merchant: Merchant, usage: dict) -> None:
    """Alert once per billing period at 80% and when the last allowed order is used.

    Runs inside the order's transaction, so a rejected order never alerts.
    """
    from app.services.notification_service import notify

    limit = usage["evaluations_limit"]
    if not limit:
        return
    used = usage["evaluations_used"] + 1  # counts the order being created now
    period = usage["period_start"].date().isoformat()
    meta = {"used": used, "limit": limit, "period_start": period,
            "period_end": usage["period_end"].date().isoformat()}
    if used >= limit:
        notify(db, merchant_id=merchant.id, environment="live", kind="usage.quota_reached", severity="critical",
               title="Monthly order quota reached",
               message=f"All {limit} live orders for this period are used. New orders are refused until {meta['period_end']} or a plan upgrade.",
               resource_type="usage", resource_id=period, metadata=meta, dedupe=True)
    elif used >= math.ceil(limit * QUOTA_WARNING_RATIO):
        notify(db, merchant_id=merchant.id, environment="live", kind="usage.quota_warning", severity="warning",
               title="Monthly order quota almost used",
               message=f"{used} of {limit} live orders used this period.",
               resource_type="usage", resource_id=period, metadata=meta, dedupe=True)
