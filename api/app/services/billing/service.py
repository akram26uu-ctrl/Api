"""Buying Ordium plans and prepaid credits through Chargily Pay.

Flow: start_checkout() freezes what is bought and its price in a
BillingPayment row, then asks Chargily for a checkout and returns its URL.
Chargily's signed webhook (or a status refresh when the payer comes back)
fulfils that row exactly once: the merchant row and the payment row are
locked, and an already paid row is left alone, so a repeated or concurrent
event can never grant twice. The redirect back to Ordium grants nothing.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core import billing_plans
from app.core.config import settings
from app.models.billing import BillingPayment, CreditLot
from app.models.merchant import Merchant
from app.services.billing.chargily import LOCALES, PAYMENT_METHODS, ChargilyClient, ChargilyError, Checkout, normalize_checkout_url
from app.services.usage_service import add_months, expire_plan_if_due, plan_is_active

logger = logging.getLogger("ordium.billing")

MAX_PENDING_PER_HOUR = 10


class BillingError(Exception):
    """A purchase that cannot be made; ``code`` is a stable machine-readable reason."""

    def __init__(self, code: str, status_code: int = 400):
        super().__init__(code)
        self.code = code
        self.status_code = status_code


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _aware(value: datetime | None) -> datetime | None:
    if value is not None and value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


def _limits_dict(limits: billing_plans.Limits) -> dict:
    return {"max_stores": limits.max_stores, "max_connections": limits.max_connections, "shipping": limits.shipping}


def catalog(merchant: Merchant) -> dict:
    now = _now()
    active = plan_is_active(merchant, now)
    current_rank = billing_plans.PAID_PLANS[merchant.plan_code].rank if active else 0
    plans = []
    for plan in billing_plans.PAID_PLANS.values():
        if not active:
            action = "subscribe"
        elif plan.code == merchant.plan_code:
            action = "renew"
        elif plan.rank > current_rank:
            action = "upgrade"
        else:
            action = "unavailable"  # downgrade waits for the current plan to end
        plans.append({
            "code": plan.code,
            "name": plan.name,
            "monthly_order_limit": plan.monthly_order_limit,
            "prices": {"month": plan.price_for("month"), "year": plan.price_for("year")},
            "annual_discount_percent": plan.annual_discount_percent,
            "limits": _limits_dict(plan.limits),
            "action": action,
        })
    return {
        "enabled": settings.billing_enabled,
        "currency": "DZD",
        "free_plan": {"monthly_order_limit": billing_plans.FREE_PLAN_ORDER_LIMIT,
                      "limits": _limits_dict(billing_plans.FREE_LIMITS)},
        "credit_validity_days": billing_plans.CREDIT_VALIDITY_DAYS,
        "payment_methods": list(PAYMENT_METHODS),
        "plans": plans,
        "credit_packs": [
            {"code": p.code, "orders": p.orders, "price": p.price_dzd} for p in billing_plans.CREDIT_PACKS.values()
        ],
    }


def _resolve_product(merchant: Merchant, kind: str, code: str, interval: str | None) -> tuple[int, int, str | None]:
    """(amount, orders_granted, interval) for what the merchant asked to buy."""
    if kind == "subscription":
        plan = billing_plans.PAID_PLANS.get(code)
        if plan is None:
            raise BillingError("unknown_plan")
        if interval not in billing_plans.INTERVAL_MONTHS:
            raise BillingError("invalid_interval")
        if plan_is_active(merchant, _now()) and merchant.plan_code != plan.code:
            if billing_plans.PAID_PLANS[merchant.plan_code].rank > plan.rank:
                raise BillingError("downgrade_while_active", 409)
        return plan.price_for(interval), plan.monthly_order_limit, interval
    if kind == "credits":
        pack = billing_plans.CREDIT_PACKS.get(code)
        if pack is None:
            raise BillingError("unknown_credit_pack")
        return pack.price_dzd, pack.orders, None
    raise BillingError("invalid_kind")


def _return_url(payment_id: UUID, outcome: str) -> str:
    base = settings.public_web_base_url.rstrip("/")
    # The dashboard routes by hash; it reads these parameters on load and opens billing.
    return f"{base}/dashboard?billing_payment={payment_id}&billing_result={outcome}"


def _webhook_url() -> str:
    return settings.public_api_base_url.rstrip("/") + "/api/v1/billing/chargily/webhook"


def start_checkout(db: Session, merchant: Merchant, *, kind: str, code: str, interval: str | None,
                   payment_method: str, locale: str, client: ChargilyClient | None = None) -> BillingPayment:
    if not settings.billing_enabled:
        raise BillingError("billing_disabled", 503)
    if payment_method not in PAYMENT_METHODS:
        raise BillingError("invalid_payment_method")
    if locale not in LOCALES:
        locale = "ar"
    expire_plan_if_due(db, merchant)
    amount, orders, interval = _resolve_product(merchant, kind, code, interval)

    recent = db.query(BillingPayment).filter(
        BillingPayment.merchant_id == merchant.id,
        BillingPayment.status == "pending",
        BillingPayment.created_at >= _now() - timedelta(hours=1),
    ).count()
    if recent >= MAX_PENDING_PER_HOUR:
        raise BillingError("too_many_pending_checkouts", 429)

    payment = BillingPayment(
        merchant_id=merchant.id, kind=kind, product_code=code, interval=interval,
        orders_granted=orders, amount_dzd=amount, status="pending", payment_method=payment_method,
        livemode=settings.chargily_mode == "live",
    )
    db.add(payment)
    db.commit()  # no transaction stays open across the Chargily call

    if kind == "subscription":
        description = f"Ordium {billing_plans.plan_name(code)} ({'annual' if interval == 'year' else 'monthly'})"
    else:
        description = f"Ordium prepaid credits: {orders} orders"
    try:
        checkout = (client or ChargilyClient()).create_checkout(
            amount=amount, payment_method=payment_method, locale=locale, description=description,
            success_url=_return_url(payment.id, "success"), failure_url=_return_url(payment.id, "failure"),
            webhook_endpoint=_webhook_url(),
            metadata={"payment_id": str(payment.id), "merchant_id": str(merchant.id)},
        )
    except ChargilyError as exc:
        payment.status = "failed"
        payment.error = f"checkout_create: {exc}"[:255]
        db.commit()
        raise BillingError("payment_provider_unavailable", 502) from exc

    payment.chargily_checkout_id = checkout.id
    payment.checkout_url = checkout.checkout_url
    db.commit()
    return payment


def _lock_payment(db: Session, payment_id: UUID) -> BillingPayment | None:
    return db.execute(
        select(BillingPayment).where(BillingPayment.id == payment_id)
        .with_for_update().execution_options(populate_existing=True)
    ).scalar_one_or_none()


def apply_checkout(db: Session, payment_id: UUID, checkout: Checkout, event_id: str | None = None) -> BillingPayment | None:
    """Bring the payment in line with Chargily's checkout state; fulfil once when paid."""
    # Lock order: merchant, then payment (the same order enforce_live_quota uses).
    payment = db.get(BillingPayment, payment_id)
    if payment is None:
        return None
    merchant = (
        db.query(Merchant).filter(Merchant.id == payment.merchant_id)
        .with_for_update().populate_existing().one()
    )
    payment = _lock_payment(db, payment_id)
    if payment.status == "paid":
        return payment  # already fulfilled: a repeated event changes nothing
    if event_id:
        payment.last_event_id = event_id[:100]

    if checkout.status in ("failed", "canceled"):
        if payment.status == "pending":
            payment.status = checkout.status
        return payment
    if checkout.status != "paid":
        return payment

    mismatch = None
    if checkout.id != payment.chargily_checkout_id:
        mismatch = "checkout_id"
    elif checkout.amount != payment.amount_dzd or checkout.currency != "dzd":
        mismatch = "amount"
    elif checkout.livemode != payment.livemode:
        mismatch = "livemode"
    if mismatch:
        payment.error = f"paid_but_{mismatch}_mismatch"
        logger.error("Chargily paid checkout %s does not match payment %s (%s)", checkout.id, payment.id, mismatch)
        return payment

    now = _now()
    payment.status = "paid"
    payment.paid_at = now
    payment.chargily_fees_dzd = checkout.fees
    if payment.kind == "subscription":
        _activate_plan(db, merchant, payment, now)
    else:
        db.add(CreditLot(
            merchant_id=merchant.id, payment_id=payment.id, quantity=payment.orders_granted,
            remaining=payment.orders_granted,
            expires_at=now + timedelta(days=billing_plans.CREDIT_VALIDITY_DAYS),
        ))
    db.flush()
    _paid_side_effects(db, merchant, payment)
    return payment


def _activate_plan(db: Session, merchant: Merchant, payment: BillingPayment, now: datetime) -> None:
    expire_plan_if_due(db, merchant, now)
    plan = billing_plans.PAID_PLANS[payment.product_code]
    months = billing_plans.INTERVAL_MONTHS[payment.interval or "month"]
    if plan_is_active(merchant, now) and merchant.plan_code == plan.code:
        # Renewal: the new months follow the current ones; the cycle anchor is kept.
        start = _aware(merchant.plan_expires_at)
        merchant.plan_expires_at = add_months(start, months)
    elif plan_is_active(merchant, now) and billing_plans.PAID_PLANS[merchant.plan_code].rank > plan.rank:
        # A higher plan was bought while this lower one was being paid (checkout refuses a
        # downgrade, so only a race gets here): never replace the higher plan. The money is
        # not lost: its value extends the current plan, at the current plan's daily price.
        current = billing_plans.PAID_PLANS[merchant.plan_code]
        extra = _days_worth(payment.amount_dzd, current.price_for(merchant.plan_interval or "month"),
                            billing_plans.INTERVAL_MONTHS[merchant.plan_interval or "month"])
        merchant.plan_expires_at = _aware(merchant.plan_expires_at) + timedelta(days=extra)
        payment.error = f"paid_while_higher_plan_active:extended_{extra}d"
        logger.warning("Payment %s for %s arrived while %s is active; extended %s days",
                       payment.id, plan.code, merchant.plan_code, extra)
        payment.period_start = now
        payment.period_end = _aware(merchant.plan_expires_at)
        return
    else:
        # New plan or upgrade: starts now with a fresh cycle and quota. On an upgrade the
        # unused part of the plan being replaced is not lost: its value becomes extra days
        # of the new plan (at the new plan's daily price).
        carried_days = 0
        if plan_is_active(merchant, now) and merchant.plan_code in billing_plans.PAID_PLANS:
            unused = _unused_plan_value(db, merchant, now)
            carried_days = _days_worth(unused, payment.amount_dzd, months)
        start = now
        merchant.plan_code = plan.code
        merchant.plan_started_at = now
        merchant.plan_expires_at = add_months(now, months) + timedelta(days=carried_days)
        merchant.quota_period_start = now
        if carried_days:
            payment.error = f"upgrade_carried_{carried_days}d"
    merchant.plan_interval = payment.interval
    merchant.monthly_order_limit = plan.monthly_order_limit
    if plan.limits.shipping:
        _release_plan_holds(db, merchant.id, now)
    payment.period_start = start
    payment.period_end = _aware(merchant.plan_expires_at)


def _unused_plan_value(db: Session, merchant: Merchant, now: datetime) -> int:
    """DZD value of the current plan's paid time that is still ahead of ``now``.

    Each paid subscription payment of the current plan covers [period_start, period_end);
    its unused value is the share of that span still to come. Renewals stack, so every
    payment whose period ends after now contributes.
    """
    rows = db.query(BillingPayment).filter(
        BillingPayment.merchant_id == merchant.id,
        BillingPayment.kind == "subscription",
        BillingPayment.status == "paid",
        BillingPayment.product_code == merchant.plan_code,
    ).all()
    value = 0.0
    for row in rows:
        start, end = _aware(row.period_start), _aware(row.period_end)
        if start is None or end is None or end <= now or end <= start:
            continue
        span = (end - start).total_seconds()
        left = (end - max(start, now)).total_seconds()
        value += row.amount_dzd * left / span
    return int(value)


def _days_worth(value_dzd: int, price_dzd: int, months: int) -> int:
    """Whole days of a plan that ``value_dzd`` buys, at ``price_dzd`` for ``months`` months."""
    if value_dzd <= 0 or price_dzd <= 0:
        return 0
    daily = price_dzd / (months * 30)
    return int(value_dzd // daily)


def _release_plan_holds(db: Session, merchant_id, now: datetime) -> None:
    """Shipments parked because the old plan had no shipping go back to dispatch."""
    from app.models.shipment import Shipment
    db.query(Shipment).filter(
        Shipment.merchant_id == merchant_id, Shipment.status == "pending_dispatch",
        Shipment.hold_reason == "plan_no_shipping",
    ).update({Shipment.hold_reason: None, Shipment.next_attempt_at: now}, synchronize_session=False)


def _paid_side_effects(db: Session, merchant: Merchant, payment: BillingPayment) -> None:
    from app.services.audit_service import AuditService
    from app.services.notification_service import notify

    AuditService(db).record(
        action="billing.payment_paid", resource_type="billing_payment", resource_id=payment.id,
        merchant_id=merchant.id, environment="live",
        metadata={"kind": payment.kind, "product": payment.product_code, "interval": payment.interval,
                  "amount_dzd": payment.amount_dzd, "error": payment.error},
    )
    if payment.kind == "subscription":
        meta = {"plan": billing_plans.plan_name(payment.product_code),
                "date": payment.period_end.date().isoformat() if payment.period_end else ""}
        notify(db, merchant_id=merchant.id, environment="live", kind="billing.plan_activated", severity="info",
               title="Plan activated",
               message=f"Your {meta['plan']} plan is active until {meta['date']}.",
               resource_type="billing_payment", resource_id=payment.id, metadata=meta, dedupe=True)
    else:
        notify(db, merchant_id=merchant.id, environment="live", kind="billing.credits_added", severity="info",
               title="Prepaid credits added",
               message=f"{payment.orders_granted} prepaid order credits were added to your account.",
               resource_type="billing_payment", resource_id=payment.id,
               metadata={"orders": payment.orders_granted}, dedupe=True)


def handle_webhook_event(db: Session, event: dict) -> str:
    """Apply one verified Chargily event. Returns what happened, for logs and tests."""
    event_type = str(event.get("type") or "")
    data = event.get("data")
    if not event_type.startswith("checkout.") or not isinstance(data, dict):
        return "ignored"
    from app.services.billing.chargily import parse_checkout

    checkout = parse_checkout(data)
    payment = db.scalar(select(BillingPayment).where(BillingPayment.chargily_checkout_id == checkout.id))
    if payment is None:
        logger.warning("Chargily event %s for unknown checkout %s", event.get("id"), checkout.id)
        return "unknown_checkout"
    result = apply_checkout(db, payment.id, checkout, event_id=str(event.get("id") or ""))
    return result.status if result else "unknown_checkout"


def refresh_payment(db: Session, merchant: Merchant, payment_id: UUID,
                    client: ChargilyClient | None = None) -> BillingPayment | None:
    """Status for the return page: asks Chargily when the webhook has not arrived yet."""
    payment = db.get(BillingPayment, payment_id)
    if payment is None or payment.merchant_id != merchant.id:
        return None
    if payment.status != "pending" or not payment.chargily_checkout_id or not settings.billing_enabled:
        return payment
    try:
        checkout = (client or ChargilyClient()).retrieve_checkout(payment.chargily_checkout_id)
    except ChargilyError as exc:
        logger.info("Chargily status refresh failed for %s: %s", payment.id, exc)
        return payment
    apply_checkout(db, payment.id, checkout)
    db.commit()
    return db.get(BillingPayment, payment_id)


def serialize_payment(payment: BillingPayment) -> dict:
    return {
        "id": str(payment.id),
        "kind": payment.kind,
        "product_code": payment.product_code,
        "product_name": billing_plans.plan_name(payment.product_code) if payment.kind == "subscription" else None,
        "interval": payment.interval,
        "orders_granted": payment.orders_granted,
        "amount_dzd": payment.amount_dzd,
        "status": payment.status,
        "payment_method": payment.payment_method,
        "checkout_url": normalize_checkout_url(payment.checkout_url) if payment.status == "pending" else None,
        "period_start": _aware(payment.period_start),
        "period_end": _aware(payment.period_end),
        "paid_at": _aware(payment.paid_at),
        "created_at": _aware(payment.created_at),
        "needs_attention": bool(payment.error and payment.status == "paid") or (payment.error or "").startswith("paid_but_"),
    }
