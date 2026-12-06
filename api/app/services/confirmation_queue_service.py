"""Confirmation work queue (D10, D11) and order claims (D12, D13).

Queue membership (D11): pending orders of the merchant/environment/store whose
latest risk decision is not REJECT and that are open, or scheduled and due.

Order (D10):
  1. call-backs whose time has come, oldest appointment first;
  2. orders not called yet (open), oldest first;
  3. "no answer" retries whose time has come, fewest attempts then oldest attempt.

A retry is told apart from a customer call-back by the attempt that scheduled it:
the ``no_answer`` attempt whose ``callback_at`` equals the order's ``callback_at``.

Claims are atomic: PostgreSQL picks with ``FOR UPDATE SKIP LOCKED``; every
dialect then takes the claim with a conditional UPDATE and checks ``rowcount``.
"""
from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from uuid import UUID

from sqlalchemy import and_, case, exists, or_, select, update
from sqlalchemy.orm import Session

from app.models.enums import OrderStatus, QueueState, RiskDecision
from app.models.order import Order
from app.models.order_confirmation_attempt import OrderConfirmationAttempt
from app.models.risk_assessment import RiskAssessment
from app.services.confirmation_schedule import as_utc
from app.services.confirmation_service import Actor

CLAIM_TTL = timedelta(minutes=10)  # D12
SCOPES = ("all", "mine", "unreachable", "scheduled")
_NEXT_BATCH = 25


@dataclass(frozen=True)
class QueueScope:
    merchant_id: UUID
    environment: str
    store_id: UUID | None = None


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def claim_is_active(order: Order, now: datetime | None = None) -> bool:
    if not order.claimed_by or order.claimed_until is None:
        return False
    return as_utc(order.claimed_until) > (now or utcnow())


def claimed_by_other(order: Order, actor: Actor, now: datetime | None = None) -> bool:
    return claim_is_active(order, now) and order.claimed_by != actor.id


def is_resolved(order: Order) -> bool:
    """No longer waiting for confirmation: not pending, or taken out of the queue."""
    return order.status != OrderStatus.PENDING or order.queue_state == QueueState.CLOSED.value


# ---- SQL building blocks ---------------------------------------------------

def _latest_decision():
    return (
        select(RiskAssessment.decision)
        .where(RiskAssessment.order_id == Order.id)
        .order_by(RiskAssessment.created_at.desc())
        .limit(1)
        .correlate(Order)
        .scalar_subquery()
    )


def _is_retry():
    """The order's current schedule came from a ``no_answer`` attempt."""
    return exists().where(
        OrderConfirmationAttempt.order_id == Order.id,
        OrderConfirmationAttempt.outcome == "no_answer",
        OrderConfirmationAttempt.callback_at == Order.callback_at,
    ).correlate(Order)


def _base(db: Session, scope: QueueScope):
    decision = _latest_decision()
    query = db.query(Order).filter(
        Order.merchant_id == scope.merchant_id,
        Order.environment == scope.environment,
        Order.status == OrderStatus.PENDING,
        or_(decision.is_(None), decision != RiskDecision.REJECT),
    )
    if scope.store_id is not None:
        query = query.filter(Order.store_id == scope.store_id)
    return query


def _due(now: datetime):
    return or_(
        Order.queue_state == QueueState.OPEN.value,
        and_(Order.queue_state == QueueState.SCHEDULED.value, Order.callback_at.is_not(None), Order.callback_at <= now),
    )


def _category():
    return case(
        (and_(Order.queue_state == QueueState.SCHEDULED.value, _is_retry()), 3),
        (Order.queue_state == QueueState.SCHEDULED.value, 1),
        else_=2,
    )


def _queue_order():
    category = _category()
    return (
        category.asc(),
        case((category == 1, Order.callback_at), else_=None).asc(),
        case((category == 2, Order.created_at), else_=None).asc(),
        case((category == 3, Order.attempt_count), else_=None).asc(),
        case((category == 3, Order.last_attempt_at), else_=None).asc(),
        Order.created_at.asc(),
        Order.id.asc(),
    )


def _claim_free(now: datetime, actor: Actor | None = None):
    conditions = [Order.claimed_by.is_(None), Order.claimed_until.is_(None), Order.claimed_until <= now]
    if actor is not None:
        conditions.append(Order.claimed_by == actor.id)
    return or_(*conditions)


def scoped_query(db: Session, scope: QueueScope, which: str, actor: Actor, now: datetime | None = None):
    now = now or utcnow()
    query = _base(db, scope)
    if which == "unreachable":
        return query.filter(Order.queue_state == QueueState.UNREACHABLE.value).order_by(
            Order.last_attempt_at.asc(), Order.created_at.asc(), Order.id.asc())
    if which == "scheduled":
        return query.filter(
            Order.queue_state == QueueState.SCHEDULED.value, Order.callback_at > now,
        ).order_by(Order.callback_at.asc(), Order.id.asc())
    query = query.filter(_due(now))
    if which == "mine":
        query = query.filter(Order.assigned_to == actor.id)
    return query.order_by(*_queue_order())


def counts(db: Session, scope: QueueScope, actor: Actor, now: datetime | None = None) -> dict[str, int]:
    now = now or utcnow()
    return {
        "due": scoped_query(db, scope, "all", actor, now).order_by(None).count(),
        "scheduled": scoped_query(db, scope, "scheduled", actor, now).order_by(None).count(),
        "unreachable": scoped_query(db, scope, "unreachable", actor, now).order_by(None).count(),
        "mine": scoped_query(db, scope, "mine", actor, now).order_by(None).count(),
    }


# ---- claims ----------------------------------------------------------------

def try_claim(db: Session, order_id: UUID, actor: Actor, now: datetime | None = None) -> datetime | None:
    """Claim one order if it is still pending and free (or already ours).
    Returns the new ``claimed_until`` or None when someone else holds it."""
    now = now or utcnow()
    until = now + CLAIM_TTL
    result = db.execute(
        update(Order)
        .where(
            Order.id == order_id,
            Order.status == OrderStatus.PENDING,
            Order.queue_state != QueueState.CLOSED.value,
            _claim_free(now, actor),
        )
        .values(claimed_by=actor.id, claimed_until=until, claimed_by_name=actor.name)
        .execution_options(synchronize_session=False)
    )
    return until if result.rowcount == 1 else None


def release_claim(db: Session, order_id: UUID, actor: Actor) -> bool:
    result = db.execute(
        update(Order)
        .where(Order.id == order_id, Order.claimed_by == actor.id)
        .values(claimed_by=None, claimed_until=None, claimed_by_name=None)
        .execution_options(synchronize_session=False)
    )
    return result.rowcount == 1


def _release_held(db: Session, scope: QueueScope, actor: Actor) -> list[UUID]:
    """Drop the caller's other unsaved claims in the same selection as the pick
    (merchant/environment and, when one is chosen, store) and return their ids, so
    "next" moves on instead of handing the skipped order straight back. A claim the
    caller holds in another store's queue is left alone."""
    query = db.query(Order.id).filter(
        Order.merchant_id == scope.merchant_id, Order.environment == scope.environment,
        Order.claimed_by == actor.id,
    )
    if scope.store_id is not None:
        query = query.filter(Order.store_id == scope.store_id)
    held = [row[0] for row in query.all()]
    if held:
        db.execute(
            update(Order)
            .where(Order.id.in_(held), Order.claimed_by == actor.id)
            .values(claimed_by=None, claimed_until=None, claimed_by_name=None)
            .execution_options(synchronize_session=False)
        )
    return held


def claim_next(db: Session, scope: QueueScope, actor: Actor, now: datetime | None = None,
               exclude: Iterable[UUID] = ()) -> tuple[UUID, datetime] | None:
    """Claim the next due order: assigned to this actor first, then unassigned (D10, D13).

    The caller's earlier unsaved claims are released first and skipped in this pick;
    orders anyone else holds are skipped. Returns None when nothing is left (the
    caller should roll back so the released claims stay as they were)."""
    now = now or utcnow()
    # ``exclude``: orders the caller just finished (e.g. needs_review reopens one) — skipped for this pick only.
    skip: set[UUID] = set(_release_held(db, scope, actor)) | set(exclude)
    query = (
        _base(db, scope)
        .filter(_due(now), or_(Order.assigned_to == actor.id, Order.assigned_to.is_(None)), _claim_free(now))
        .order_by(case((Order.assigned_to == actor.id, 0), else_=1).asc(), *_queue_order())
    )

    def remaining():
        return query.filter(~Order.id.in_(skip)) if skip else query

    if db.get_bind().dialect.name == "postgresql":
        # Concurrent "next" presses skip each other's locked candidate instead of waiting;
        # a candidate whose claim changed under us is skipped and the next one tried.
        for _ in range(_NEXT_BATCH):
            candidate = remaining().with_for_update(skip_locked=True, of=Order).limit(1).first()
            if candidate is None:
                return None
            until = try_claim(db, candidate.id, actor, now)
            if until is not None:
                return candidate.id, until
            skip.add(candidate.id)
        return None

    # SQLite (and others): conditional UPDATE per candidate; a lost race shows as rowcount 0.
    for _ in range(4):
        ids = [row[0] for row in remaining().with_entities(Order.id).limit(_NEXT_BATCH).all()]
        if not ids:
            return None
        for order_id in ids:
            until = try_claim(db, order_id, actor, now)
            if until is not None:
                return order_id, until
            skip.add(order_id)
    return None


def claimer_name(order: Order) -> str | None:
    return order.claimed_by_name if order.claimed_by else None
