"""Single place that applies an order-confirmation result.

Used by the manual dashboard flow (POST /orders/{id}/confirmation-attempts)
and by the automatic WhatsApp reply webhook, so both follow the same status
transition rules and produce the same notification / merchant webhook.
"""
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from uuid import UUID

from sqlalchemy.orm import Session

from app.models.enums import CancelReason, OrderStatus, QueueState
from app.models.merchant import Merchant
from app.services.confirmation_schedule import as_utc, next_call_window
from app.services.notification_service import notify as notify_merchant
from app.models.order import Order
from app.models.order_confirmation_attempt import OrderConfirmationAttempt
from app.services.webhook_service import WebhookService

logger = logging.getLogger(__name__)


class ConfirmationConflict(ValueError):
    """The order's current status does not allow this confirmation result."""


@dataclass
class Actor:
    """Who recorded the attempt (team member id or ``owner``; D18)."""
    id: str
    name: str | None = None


# Results that cancel the order; wrong_number/duplicate carry themselves as reason (D3).
CANCEL_OUTCOMES = frozenset({"cancelled", "wrong_number", "duplicate"})
SCHEDULE_OUTCOMES = frozenset({"callback", "callback_requested", "postponed"})

_DEFAULTS = {"max_attempts": 4, "retry_minutes": 120, "call_start": "08:00",
             "call_end": "21:00", "on_max": "unreachable"}


def _merchant_settings(db: Session, order: Order) -> dict:
    merchant = db.get(Merchant, order.merchant_id)
    if merchant is None:
        return dict(_DEFAULTS)
    return {
        "max_attempts": merchant.confirmation_max_attempts or _DEFAULTS["max_attempts"],
        "retry_minutes": merchant.confirmation_retry_minutes or _DEFAULTS["retry_minutes"],
        "call_start": merchant.confirmation_call_start or _DEFAULTS["call_start"],
        "call_end": merchant.confirmation_call_end or _DEFAULTS["call_end"],
        "on_max": merchant.confirmation_on_max or _DEFAULTS["on_max"],
    }


def _retry_at(now: datetime, cfg: dict) -> datetime:
    """When an unanswered attempt is retried (D7 interval, moved into D8 hours)."""
    return next_call_window(now + timedelta(minutes=cfg["retry_minutes"]), cfg["call_start"], cfg["call_end"])


def claim_active(order: Order, now: datetime) -> bool:
    return bool(order.claimed_by) and order.claimed_until is not None and as_utc(order.claimed_until) > now


def _release_claim(order: Order) -> None:
    order.claimed_by = None
    order.claimed_until = None
    order.claimed_by_name = None


def _latest_manual_outcome(db: Session, order: Order) -> str | None:
    """Outcome of the latest attempt a person recorded (``contact_started`` ignored)."""
    row = (
        db.query(OrderConfirmationAttempt.outcome)
        .filter(
            OrderConfirmationAttempt.order_id == order.id,
            OrderConfirmationAttempt.channel != "whatsapp",
            OrderConfirmationAttempt.outcome != "contact_started",
        )
        .order_by(OrderConfirmationAttempt.created_at.desc(), OrderConfirmationAttempt.id.desc())
        .first()
    )
    return row[0] if row else None


def _no_manual_no_answer_yet(db: Session, order: Order) -> bool:
    """True when no person has recorded a no_answer on this order yet."""
    return db.query(OrderConfirmationAttempt.id).filter(
        OrderConfirmationAttempt.order_id == order.id,
        OrderConfirmationAttempt.channel != "whatsapp",
        OrderConfirmationAttempt.outcome == "no_answer",
    ).first() is None


def _keeps_agreed_schedule(db: Session, order: Order, retry_at: datetime) -> bool:
    """A WhatsApp no-reply must not override a time agreed with the customer: a
    scheduled call later than the retry it would set, or a callback/postponement
    that was the latest result a person recorded."""
    if (order.queue_state == QueueState.SCHEDULED.value and order.callback_at is not None
            and as_utc(order.callback_at) > retry_at):
        return True
    return _latest_manual_outcome(db, order) in SCHEDULE_OUTCOMES


def _cancel_status(order: Order) -> None:
    if order.status not in {OrderStatus.PENDING, OrderStatus.CONFIRMED, OrderStatus.CANCELLED}:
        raise ConfirmationConflict("A fulfilled order cannot be cancelled through confirmation")
    order.status = OrderStatus.CANCELLED


def apply_confirmation(
    db: Session,
    order: Order,
    *,
    channel: str,
    outcome: str,
    notes: str | None = None,
    api_key_id: UUID | None = None,
    update_status: bool = True,
    notify: bool = False,
    actor: Actor | None = None,
    reason_code: str | None = None,
    callback_at: datetime | None = None,
    handle_seconds: int | None = None,
    now: datetime | None = None,
) -> OrderConfirmationAttempt:
    now = as_utc(now) if now is not None else datetime.now(timezone.utc)
    # D20: only the first no-answer a person records may trigger the WhatsApp message.
    first_manual_no_answer = (
        outcome == "no_answer" and not (channel == "whatsapp" and actor is None)
        and _no_manual_no_answer_yet(db, order)
    )
    if outcome in ("wrong_number", "duplicate"):
        reason_code = outcome
    elif outcome != "cancelled":
        reason_code = None

    # Status transitions (unchanged rules for confirmed / cancelled).
    if update_status and outcome == "confirmed":
        if order.status not in {OrderStatus.PENDING, OrderStatus.CONFIRMED}:
            raise ConfirmationConflict("This order can no longer be confirmed")
        order.status = OrderStatus.CONFIRMED
    elif update_status and outcome in CANCEL_OUTCOMES:
        _cancel_status(order)

    # Queue effects. ``contact_started`` (sent on every call click) is not an attempt.
    if outcome != "contact_started":
        order.last_attempt_at = now
    # Automatic WhatsApp results (webhook reply / expiry: no actor) never take a live
    # claim away from the team member holding it unless the customer's answer closes
    # the order. A person logging a call on the whatsapp channel (the endpoint always
    # passes an actor) follows the manual rules.
    automatic = channel == "whatsapp" and actor is None
    closes = update_status and (outcome == "confirmed" or outcome in CANCEL_OUTCOMES)

    def release() -> None:
        if automatic and not closes and claim_active(order, now):
            return
        _release_claim(order)
    shipping_hook: str | None = {"confirmed": "confirmed"}.get(outcome) or (
        "cancelled" if outcome in CANCEL_OUTCOMES else None)
    attempt_callback_at: datetime | None = None
    auto_cancelled = False
    # Retry / schedule / review only move orders still waiting in the queue. A
    # late WhatsApp expiry or reply on a confirmed/cancelled order is recorded only.
    in_queue = order.status == OrderStatus.PENDING and order.queue_state != QueueState.CLOSED.value
    if outcome == "contact_started":
        pass  # legacy marker: no queue or status effect
    elif not in_queue and outcome not in CANCEL_OUTCOMES and outcome != "confirmed":
        pass  # order already resolved: record the attempt only
    elif outcome == "confirmed" or outcome in CANCEL_OUTCOMES:
        if update_status:
            order.queue_state = QueueState.CLOSED.value
            order.callback_at = None
        release()
    elif outcome == "no_answer" and automatic and _keeps_agreed_schedule(
            db, order, _retry_at(now, _merchant_settings(db, order))):
        pass  # unanswered WhatsApp on an agreed callback/postponement: record only
    elif outcome == "no_answer":
        cfg = _merchant_settings(db, order)
        order.attempt_count = (order.attempt_count or 0) + 1
        release()
        if order.attempt_count >= cfg["max_attempts"]:
            order.callback_at = None
            if cfg["on_max"] == "cancel":
                # D9 cancel: an explicit merchant setting, honoured on every channel
                # (also WhatsApp expiry with update_status=False); order is pending here.
                order.status = OrderStatus.CANCELLED
                auto_cancelled = True
                order.queue_state = QueueState.CLOSED.value
                _release_claim(order)  # the order is closed: no claim survives
                if automatic:
                    # No actor to attribute it to (a person's attempt settles it below).
                    order.pending_upsell = None
                reason_code = CancelReason.UNREACHABLE.value
                shipping_hook = "cancelled"
            else:
                order.queue_state = QueueState.UNREACHABLE.value
        else:
            attempt_callback_at = _retry_at(now, cfg)
            order.queue_state = QueueState.SCHEDULED.value
            order.callback_at = attempt_callback_at
    elif outcome in SCHEDULE_OUTCOMES:
        cfg = _merchant_settings(db, order)
        target = as_utc(callback_at) if callback_at is not None else now + timedelta(minutes=cfg["retry_minutes"])
        attempt_callback_at = next_call_window(target, cfg["call_start"], cfg["call_end"])
        order.queue_state = QueueState.SCHEDULED.value
        order.callback_at = attempt_callback_at
        release()
    elif outcome == "needs_review":
        order.queue_state = QueueState.OPEN.value
        order.callback_at = None
        release()

    upsell_amount = None
    if outcome != "contact_started" and (not automatic or closes):
        # D17: the claimer's edit upsell goes to their next attempt; anyone else's discards it.
        from app.services.order_edit_service import take_pending_upsell
        upsell_amount = take_pending_upsell(db, order, actor)

    attempt = OrderConfirmationAttempt(
        order_id=order.id,
        merchant_id=order.merchant_id,
        store_id=order.store_id,
        api_key_id=api_key_id,
        environment=order.environment,
        channel=channel,
        outcome=outcome,
        notes=notes.strip()[:1000] if notes else None,
        actor_id=actor.id if actor else None,
        actor_name=actor.name if actor else None,
        reason_code=reason_code,
        callback_at=attempt_callback_at,
        handle_seconds=handle_seconds,
        upsell_amount=upsell_amount,
    )
    db.add(attempt)
    db.flush()  # persist the attempt before the best-effort WhatsApp enqueue's savepoint

    if (first_manual_no_answer and order.status == OrderStatus.PENDING
            and order.queue_state != QueueState.CLOSED.value):
        from app.services.whatsapp_service import enqueue_unreachable
        enqueue_unreachable(db, order, db.get(Merchant, order.merchant_id))

    if notify or auto_cancelled:
        # An automatic cancellation is always worth telling the merchant about.
        kind_key = "unreachable_cancelled" if auto_cancelled else outcome
        severity = {"confirmed": "info"}.get(outcome, "warning")
        notify_merchant(
            db,
            merchant_id=order.merchant_id,
            store_id=order.store_id,
            environment=order.environment,
            kind=f"order.confirmation.{kind_key}",
            severity=severity,
            title=_TITLES.get(kind_key, "Order confirmation update"),
            message=f"Order {order.external_order_id}: customer confirmation result is {outcome.upper()} ({channel}).",
            resource_type="order",
            resource_id=order.id,
            metadata={"order_id": str(order.id), "external_order_id": order.external_order_id,
                      "channel": channel, "outcome": outcome},
        )

    WebhookService(db).enqueue(
        order.merchant_id, order.environment, "order.confirmation.updated",
        {"order_id": str(order.id), "external_order_id": order.external_order_id,
         "environment": order.environment, "channel": channel, "outcome": outcome,
         "order_status": order.status.value, "reason_code": reason_code,
         "callback_at": attempt_callback_at.isoformat() if attempt_callback_at else None},
        store_id=order.store_id,
    )
    db.flush()
    if shipping_hook is not None:
        # Shipping must never break the confirmation itself.
        try:
            from app.services.shipping_service import ShippingService
            with db.begin_nested():
                service = ShippingService(db)
                if shipping_hook == "confirmed":
                    service.on_confirmed(order)
                else:
                    service.on_cancelled(order)
        except Exception:
            logger.exception("shipping hook failed for order %s", order.id)
    return attempt


_TITLES = {
    "confirmed": "Customer confirmed the order",
    "cancelled": "Customer cancelled the order",
    "no_answer": "Customer did not answer",
    "needs_review": "Customer replied — review needed",
    "callback": "Customer asked to be called back",
    "callback_requested": "Customer asked to be called back",
    "wrong_number": "Wrong phone number",
    "duplicate": "Duplicate order cancelled",
    "postponed": "Customer postponed the order",
    "unreachable_cancelled": "Order cancelled after unanswered calls",
}
