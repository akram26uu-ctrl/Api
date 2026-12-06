"""Merchant/store-scoped order-confirmation metrics derived from the audit log."""
from datetime import date

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.api.dependencies import get_database, require_api_scope
from app.api.store_scope import requested_store_id
from app.models.api_key import ApiKey
from app.models.enums import OrderStatus
from app.models.order import Order
from app.models.order_confirmation_attempt import OrderConfirmationAttempt
from app.models.order_outcome import OrderOutcome
from app.schemas.order_confirmation import CancelReasonCode
from app.services.analytics_service import DEFAULT_TIMEZONE, PRESETS, AnalyticsInputError, resolve_period
from app.services.confirmation_service import CANCEL_OUTCOMES

router = APIRouter(prefix="/order-confirmations", tags=["Order Confirmations"])


@router.get("/metrics")
def get_order_confirmation_metrics(
    store_id: str | None = Query(default=None),
    db: Session = Depends(get_database),
    api_key: ApiKey = Depends(require_api_scope("orders:read")),
):
    """Return counters for the active merchant, API environment and optional store.

    The conversion denominator is unique orders with at least one recorded
    confirmation event, not all incoming orders. This avoids counting orders
    nobody has attempted to confirm as failed confirmations. `unstarted_pending`
    is shown separately so the team can see untouched work.
    """
    selected_store = requested_store_id(db, api_key, store_id)
    orders = db.query(Order).filter(
        Order.merchant_id == api_key.merchant_id,
        Order.environment == api_key.environment,
    )
    attempts = db.query(OrderConfirmationAttempt).filter(
        OrderConfirmationAttempt.merchant_id == api_key.merchant_id,
        OrderConfirmationAttempt.environment == api_key.environment,
    )
    if selected_store is not None:
        orders = orders.filter(Order.store_id == selected_store)
        attempts = attempts.filter(OrderConfirmationAttempt.store_id == selected_store)

    attempted_order_ids = attempts.with_entities(OrderConfirmationAttempt.order_id).distinct().statement
    touched = orders.filter(Order.id.in_(attempted_order_ids))
    attempted_orders = touched.count()
    confirmed = touched.filter(Order.status == OrderStatus.CONFIRMED).count()
    cancelled = touched.filter(Order.status == OrderStatus.CANCELLED).count()
    in_progress = touched.filter(Order.status == OrderStatus.PENDING).count()
    untouched_pending = orders.filter(
        Order.status == OrderStatus.PENDING,
        ~Order.id.in_(attempted_order_ids),
    ).count()
    total_attempts = attempts.count()
    rate = round((confirmed / attempted_orders) * 100, 1) if attempted_orders else 0.0

    return {
        "attempted_orders": attempted_orders,
        "confirmed_orders": confirmed,
        "cancelled_orders": cancelled,
        "in_progress_orders": in_progress,
        "unstarted_pending_orders": untouched_pending,
        "total_attempts": total_attempts,
        "confirmation_rate": rate,
        "average_attempts_per_order": round(total_attempts / attempted_orders, 2) if attempted_orders else 0.0,
        "rate_denominator": "unique_orders_with_confirmation_activity",
    }


def _scoped_attempts(db, api_key, store_id, preset, date_from, date_to, tz):
    try:
        start, end, _ = resolve_period(preset, date_from, date_to, tz)
    except AnalyticsInputError as exc:
        raise HTTPException(422, str(exc)) from exc
    selected_store = requested_store_id(db, api_key, store_id)
    query = db.query(OrderConfirmationAttempt).filter(
        OrderConfirmationAttempt.merchant_id == api_key.merchant_id,
        OrderConfirmationAttempt.environment == api_key.environment,
        OrderConfirmationAttempt.created_at >= start,
        OrderConfirmationAttempt.created_at < end,
    )
    if selected_store is not None:
        query = query.filter(OrderConfirmationAttempt.store_id == selected_store)
    return query


def _group_key(attempt: OrderConfirmationAttempt) -> str | None:
    actor = attempt.actor_id
    if actor:
        return "api" if actor.startswith("api_key:") else actor
    return "whatsapp" if attempt.channel == "whatsapp" else None


def _rate(numerator: int, denominator: int) -> float | None:
    return round(numerator / denominator, 4) if denominator else None


@router.get("/agents")
def get_agent_performance(
    preset: str = Query(default="last_30_days", description="|".join(PRESETS)),
    date_from: date | None = Query(default=None, alias="from"),
    date_to: date | None = Query(default=None, alias="to"),
    tz: str = Query(default=DEFAULT_TIMEZONE, max_length=64),
    store_id: str | None = Query(default=None),
    db: Session = Depends(get_database),
    api_key: ApiKey = Depends(require_api_scope("orders:read")),
):
    """Per-actor confirmation performance (D19) for attempts created in the period.

    - calls: attempts except the ``contact_started`` marker.
    - confirmed / cancelled: attempts with outcome confirmed / in cancelled, wrong_number, duplicate.
    - confirm_rate: confirmed / (confirmed + cancelled), null when the actor resolved nothing.
    - delivered_of_confirmed_rate: among distinct orders the actor confirmed that have an
      OrderOutcome, the share delivered; null when none has an outcome yet.
    - upsell_total / avg_handle_seconds: sum of upsell_amount, mean of handle_seconds (null if none).
    """
    attempts = _scoped_attempts(db, api_key, store_id, preset, date_from, date_to, tz).filter(
        OrderConfirmationAttempt.outcome != "contact_started",
    ).order_by(OrderConfirmationAttempt.created_at.asc()).all()

    groups: dict[str, dict] = {}
    for attempt in attempts:
        key = _group_key(attempt)
        if key is None:
            continue
        row = groups.setdefault(key, {
            "actor_id": key, "actor_name": None, "calls": 0, "confirmed": 0, "cancelled": 0,
            "upsell_total": 0.0, "_handle": [], "_orders": set(),
        })
        row["calls"] += 1
        if key == "api":
            row["actor_name"] = "API"
        elif key == "whatsapp":
            row["actor_name"] = "WhatsApp"
        elif attempt.actor_name:
            row["actor_name"] = attempt.actor_name  # ascending order: the latest wins
        if attempt.outcome == "confirmed":
            row["confirmed"] += 1
            row["_orders"].add(attempt.order_id)
        elif attempt.outcome in CANCEL_OUTCOMES:
            row["cancelled"] += 1
        if attempt.upsell_amount is not None:
            row["upsell_total"] += float(attempt.upsell_amount)
        if attempt.handle_seconds is not None:
            row["_handle"].append(attempt.handle_seconds)

    outcomes: dict = {}
    order_ids = {oid for row in groups.values() for oid in row["_orders"]}
    if order_ids:
        outcomes = dict(db.query(OrderOutcome.order_id, OrderOutcome.outcome_status).filter(
            OrderOutcome.order_id.in_(order_ids)).all())

    data = []
    for row in sorted(groups.values(), key=lambda r: (-r["calls"], r["actor_id"])):
        with_outcome = [oid for oid in row["_orders"] if oid in outcomes]
        delivered = sum(1 for oid in with_outcome if outcomes[oid] == "delivered")
        handle = row.pop("_handle")
        row.pop("_orders")
        row["confirm_rate"] = _rate(row["confirmed"], row["confirmed"] + row["cancelled"])
        row["delivered_of_confirmed_rate"] = _rate(delivered, len(with_outcome))
        row["upsell_total"] = round(row["upsell_total"], 2)
        row["avg_handle_seconds"] = round(sum(handle) / len(handle), 1) if handle else None
        data.append(row)
    return {"data": data}


_REASON_KEYS = (*CancelReasonCode.__args__, "unreachable", "wrong_number", "duplicate")


@router.get("/cancel-reasons")
def get_cancel_reasons(
    preset: str = Query(default="last_30_days", description="|".join(PRESETS)),
    date_from: date | None = Query(default=None, alias="from"),
    date_to: date | None = Query(default=None, alias="to"),
    tz: str = Query(default=DEFAULT_TIMEZONE, max_length=64),
    store_id: str | None = Query(default=None),
    db: Session = Depends(get_database),
    api_key: ApiKey = Depends(require_api_scope("orders:read")),
):
    """Cancellation counts per reason (zero-filled) for attempts in the period.

    Counted attempts: outcome cancelled/wrong_number/duplicate (reason_code, falling back to
    the outcome for wrong_number/duplicate) plus automatic unreachable cancellations.
    """
    rows = _scoped_attempts(db, api_key, store_id, preset, date_from, date_to, tz).filter(
        (OrderConfirmationAttempt.outcome.in_(CANCEL_OUTCOMES))
        | (OrderConfirmationAttempt.reason_code == "unreachable"),
    ).with_entities(OrderConfirmationAttempt.outcome, OrderConfirmationAttempt.reason_code).all()
    counts = {key: 0 for key in _REASON_KEYS}
    for outcome, reason in rows:
        key = reason or (outcome if outcome in ("wrong_number", "duplicate") else "other")
        counts[key if key in counts else "other"] += 1
    return {"data": counts, "total": sum(counts.values())}
