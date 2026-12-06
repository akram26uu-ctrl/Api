"""Live-order allowance: the plan's monthly quota, then prepaid credits.

Every LIVE order counts against the current period's quota. A paid plan's
periods are monthly cycles anchored at the day it started (an annual plan is
twelve of them); the free plan uses calendar months. Once the quota is used, each
further LIVE order spends one prepaid credit (oldest-expiring lot first). With
neither left the order is refused (HTTP 429).

The spend happens inside the order's own transaction, under the merchant row
lock taken by enforce_live_quota, so a rolled-back order never costs a credit
and two concurrent orders can never spend the same one.
"""
from __future__ import annotations

import calendar
import math
from datetime import datetime, timedelta, timezone

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.core import billing_plans
from app.core.config import settings
from app.models.billing import CreditLot
from app.models.merchant import Merchant
from app.models.order import Order


def _aware(value: datetime | None) -> datetime | None:
    if value is not None and value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


def current_cycle_start(now: datetime | None = None) -> datetime:
    value = now or datetime.now(timezone.utc)
    return value.replace(day=1, hour=0, minute=0, second=0, microsecond=0)


def next_cycle_start(start: datetime) -> datetime:
    if start.month == 12:
        return start.replace(year=start.year + 1, month=1)
    return start.replace(month=start.month + 1)


def add_months(value: datetime, months: int) -> datetime:
    """Same day-of-month ``months`` later, clamped to the month's last day."""
    index = value.month - 1 + months
    year, month = value.year + index // 12, index % 12 + 1
    day = min(value.day, calendar.monthrange(year, month)[1])
    return value.replace(year=year, month=month, day=day)


def free_order_limit(merchant: Merchant | None = None) -> int:
    return billing_plans.FREE_PLAN_ORDER_LIMIT


def plan_is_active(merchant: Merchant, now: datetime) -> bool:
    expires = _aware(merchant.plan_expires_at)
    return (
        merchant.plan_code != billing_plans.FREE_PLAN_CODE
        and expires is not None
        and expires > now
    )


def expire_plan_if_due(db: Session, merchant: Merchant, now: datetime | None = None) -> bool:
    """Drop an ended paid plan back to the free plan. Returns True when it did."""
    now = now or datetime.now(timezone.utc)
    if merchant.plan_code == billing_plans.FREE_PLAN_CODE or plan_is_active(merchant, now):
        return False
    ended_plan = merchant.plan_code
    merchant.plan_code = billing_plans.FREE_PLAN_CODE
    merchant.plan_interval = None
    merchant.plan_started_at = None
    merchant.plan_expires_at = None
    merchant.monthly_order_limit = free_order_limit(merchant)
    merchant.quota_period_start = current_cycle_start(now)
    db.flush()
    from app.services.notification_service import notify
    notify(db, merchant_id=merchant.id, environment="live", kind="billing.plan_ended", severity="warning",
           title="Paid plan ended",
           message=f"Your {billing_plans.plan_name(ended_plan)} plan has ended; the free plan now applies.",
           resource_type="billing", resource_id=f"{ended_plan}:{now.date().isoformat()}",
           metadata={"plan": billing_plans.plan_name(ended_plan)}, dedupe=True)
    return True


def period_bounds(merchant: Merchant, now: datetime) -> tuple[datetime, datetime]:
    """The quota period containing ``now`` (no writes)."""
    anchor = _aware(merchant.plan_started_at)
    if plan_is_active(merchant, now) and anchor is not None and anchor <= now:
        months = (now.year - anchor.year) * 12 + (now.month - anchor.month)
        start = add_months(anchor, months)
        if start > now:
            months -= 1
            start = add_months(anchor, months)
        end = add_months(anchor, months + 1)
        expires = _aware(merchant.plan_expires_at)
        return start, min(end, expires) if expires else end
    start = current_cycle_start(now)
    return start, next_cycle_start(start)


def _effective_limit(merchant: Merchant, now: datetime) -> int:
    if merchant.plan_code != billing_plans.FREE_PLAN_CODE and not plan_is_active(merchant, now):
        return free_order_limit(merchant)  # ended, not yet rewritten
    return max(0, int(merchant.monthly_order_limit))


def _orders_used(db: Session, merchant_id, period_start: datetime) -> int:
    return int(db.query(func.count(Order.id)).filter(
        Order.merchant_id == merchant_id,
        Order.environment == "live",
        Order.created_at >= period_start,
    ).scalar() or 0)


def _live_lots(db: Session, merchant_id, now: datetime):
    return db.query(CreditLot).filter(
        CreditLot.merchant_id == merchant_id,
        CreditLot.remaining > 0,
        CreditLot.expires_at > now,
    )


def credit_balance(db: Session, merchant_id, now: datetime | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    remaining, bought, next_expiry = db.query(
        func.coalesce(func.sum(CreditLot.remaining), 0),
        func.coalesce(func.sum(CreditLot.quantity), 0),
        func.min(CreditLot.expires_at),
    ).filter(
        CreditLot.merchant_id == merchant_id,
        CreditLot.remaining > 0,
        CreditLot.expires_at > now,
    ).one()
    return {"remaining": int(remaining), "bought": int(bought), "next_expiry": _aware(next_expiry)}


def get_live_usage(db: Session, merchant: Merchant) -> dict:
    now = datetime.now(timezone.utc)
    expire_plan_if_due(db, merchant, now)
    period_start, period_end = period_bounds(merchant, now)
    if _aware(merchant.quota_period_start) != period_start:
        merchant.quota_period_start = period_start
        db.flush()
    _renewal_reminder(db, merchant, now)

    used = _orders_used(db, merchant.id, period_start)
    limit = _effective_limit(merchant, now)
    plan_used = min(used, limit)
    remaining = max(0, limit - used)
    percent = round((plan_used / limit) * 100, 1) if limit else 100.0
    credits = credit_balance(db, merchant.id, now)
    return {
        "rate_limit_per_min": settings.live_requests_per_minute,
        "plan_code": merchant.plan_code,
        "plan_name": billing_plans.plan_name(merchant.plan_code),
        "plan_interval": merchant.plan_interval,
        "plan_expires_at": _aware(merchant.plan_expires_at),
        "period_start": period_start,
        "period_end": period_end,
        "evaluations_used": used,
        "evaluations_limit": limit,
        "evaluations_remaining": remaining,
        "percent_used": min(100.0, percent),
        "credits_remaining": credits["remaining"],
        "credits_next_expiry": credits["next_expiry"],
        "orders_available": remaining + credits["remaining"],
    }


def live_quota_exhausted(db: Session, merchant_id) -> bool:
    """Lock-free pre-check; enforce_live_quota stays the authoritative gate."""
    merchant = db.get(Merchant, merchant_id)
    if merchant is None:
        return False
    now = datetime.now(timezone.utc)
    limit = _effective_limit(merchant, now)
    period_start, _ = period_bounds(merchant, now)
    if _orders_used(db, merchant.id, period_start) < limit:
        return False
    return _live_lots(db, merchant.id, now).first() is None


def enforce_live_quota(db: Session, merchant_id) -> dict:
    merchant = (
        db.query(Merchant)
        .filter(Merchant.id == merchant_id)
        .with_for_update()
        .one()
    )
    usage = get_live_usage(db, merchant)
    if usage["evaluations_used"] >= usage["evaluations_limit"]:
        lot = _spend_credit(db, merchant_id)
        if lot is None:
            usage["quota_exceeded_warning"] = True
            raise ValueError("usage_quota_exceeded")
        usage["credit_spent"] = True
        usage["credits_remaining"] -= 1
        usage["orders_available"] -= 1
        _credit_alerts(db, merchant, usage)
        return usage
    _quota_alerts(db, merchant, usage)
    return usage


def _spend_credit(db: Session, merchant_id) -> CreditLot | None:
    now = datetime.now(timezone.utc)
    lot = (
        _live_lots(db, merchant_id, now)
        .order_by(CreditLot.expires_at.asc(), CreditLot.created_at.asc())
        .with_for_update()
        .first()
    )
    if lot is None:
        return None
    lot.remaining -= 1
    db.flush()
    return lot


QUOTA_WARNING_RATIO = 0.8


def _quota_alerts(db: Session, merchant: Merchant, usage: dict) -> None:
    """Alert once per period at 80% and when the last allowed order is used.

    Runs inside the order's transaction, so a rejected order never alerts.
    """
    from app.services.notification_service import notify

    limit = usage["evaluations_limit"]
    if not limit:
        return
    used = usage["evaluations_used"] + 1  # counts the order being created now
    period = usage["period_start"].date().isoformat()
    meta = {"used": used, "limit": limit, "period_start": period,
            "period_end": usage["period_end"].date().isoformat(),
            "credits": usage.get("credits_remaining", 0)}
    if used >= limit:
        if usage.get("credits_remaining", 0) > 0:
            notify(db, merchant_id=merchant.id, environment="live", kind="usage.quota_reached_credits",
                   severity="warning", title="Monthly quota used; prepaid credits now in use",
                   message=f"All {limit} plan orders for this period are used. Further orders spend your "
                           f"{meta['credits']} prepaid credits.",
                   resource_type="usage", resource_id=period, metadata=meta, dedupe=True)
            return
        notify(db, merchant_id=merchant.id, environment="live", kind="usage.quota_reached", severity="critical",
               title="Monthly order quota reached",
               message=(f"All {limit} live orders for this period are used. Orders from your connected stores wait "
                        f"and are evaluated automatically after an upgrade or on {meta['period_end']}; "
                        "orders sent directly through the API are refused until then."),
               resource_type="usage", resource_id=period, metadata=meta, dedupe=True)
    elif used >= math.ceil(limit * QUOTA_WARNING_RATIO):
        notify(db, merchant_id=merchant.id, environment="live", kind="usage.quota_warning", severity="warning",
               title="Monthly order quota almost used",
               message=f"{used} of {limit} live orders used this period.",
               resource_type="usage", resource_id=period, metadata=meta, dedupe=True)


def _credit_alerts(db: Session, merchant: Merchant, usage: dict) -> None:
    from app.services.notification_service import notify

    balance = credit_balance(db, merchant.id)
    left = balance["remaining"]
    # One alert per purchase level: the dedupe key changes when credits are bought.
    key = f"credits:{balance['bought']}"
    if left == 0:
        notify(db, merchant_id=merchant.id, environment="live", kind="usage.credits_exhausted", severity="critical",
               title="Prepaid credits used up",
               message=("Your last prepaid credit was used. Orders from your connected stores wait until you top up "
                        "or the next period starts; orders sent directly through the API are refused."),
               resource_type="usage", resource_id=f"{key}:{usage['period_start'].date().isoformat()}",
               metadata={"period_end": usage["period_end"].date().isoformat()}, dedupe=True)
    elif balance["bought"] and left <= math.ceil(balance["bought"] * billing_plans.CREDIT_WARNING_RATIO):
        notify(db, merchant_id=merchant.id, environment="live", kind="usage.credits_low", severity="warning",
               title="Prepaid credits running low",
               message=f"{left} prepaid credits left.",
               resource_type="usage", resource_id=key, metadata={"left": left}, dedupe=True)


def _renewal_reminder(db: Session, merchant: Merchant, now: datetime) -> None:
    expires = _aware(merchant.plan_expires_at)
    if not plan_is_active(merchant, now) or expires - now > timedelta(days=billing_plans.RENEWAL_REMINDER_DAYS):
        return
    from app.services.notification_service import notify
    notify(db, merchant_id=merchant.id, environment="live", kind="billing.plan_ending", severity="warning",
           title="Plan ends soon",
           message=f"Your {billing_plans.plan_name(merchant.plan_code)} plan ends on {expires.date().isoformat()}. Renew it to keep your quota.",
           resource_type="billing", resource_id=expires.isoformat(),
           metadata={"plan": billing_plans.plan_name(merchant.plan_code), "date": expires.date().isoformat()},
           dedupe=True)
