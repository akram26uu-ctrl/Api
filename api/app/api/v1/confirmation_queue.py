"""Confirmation workspace: the call queue, "next", claims and assignment (D10–D13)."""
from __future__ import annotations

import re
from datetime import datetime
from decimal import Decimal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from pydantic import BaseModel, Field, field_validator
from sqlalchemy.orm import Session, joinedload, selectinload

from app.api.actor import get_actor
from app.api.dependencies import get_database, require_api_scope
from app.api.store_scope import requested_store_id
from app.models.api_key import ApiKey
from app.models.order import Order
from app.models.order_confirmation_attempt import OrderConfirmationAttempt
from app.services import confirmation_queue_service as queue

router = APIRouter(prefix="/confirmation/queue", tags=["Confirmation queue"])
orders_router = APIRouter(prefix="/orders", tags=["Confirmation queue"])

_ACTOR_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")


class QueueItem(BaseModel):
    order_id: str
    external_order_id: str
    customer_name: str
    phone: str | None
    wilaya: str | None
    total_amount: Decimal
    decision: str | None
    risk_score: int | None
    attempt_count: int
    callback_at: datetime | None
    assigned_to: str | None
    claimed_by: str | None
    # Who holds the claim (display name) and whether it is the caller, so the
    # workspace can show "X is working on this" without knowing member ids.
    claimed_by_name: str | None = None
    claimed_by_me: bool = False
    last_outcome: str | None
    last_attempt_at: datetime | None = None
    created_at: datetime


class QueuePage(BaseModel):
    data: list[QueueItem]
    counts: dict[str, int]


class AssigneeUpdate(BaseModel):
    assigned_to: str | None = Field(default=None, max_length=64)

    @field_validator("assigned_to")
    @classmethod
    def _valid_actor(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        if not value:
            return None
        if not _ACTOR_ID.fullmatch(value):
            raise ValueError("assigned_to must be a team member id or 'owner'")
        return value


# The confirmation-workspace UI opts in to the new conflict rules and structured
# 409 bodies with this header; other callers keep string details and old rules.
WORKSPACE_HEADER = "X-Ordium-Workspace"


def in_workspace(request: Request) -> bool:
    return (request.headers.get(WORKSPACE_HEADER) or "").strip().lower() == "queue"


def conflict(code: str, message: str, structured: bool, **extra) -> HTTPException:
    """409: ``{code, message, ...}`` for the workspace UI, the plain message otherwise."""
    detail = {"code": code, "message": message, **extra} if structured else message
    return HTTPException(status_code=status.HTTP_409_CONFLICT, detail=detail)


def claimed_by_other_error(order: Order, structured: bool) -> HTTPException:
    name = queue.claimer_name(order)
    message = (f"{name} is working on this order" if name
               else "Another team member is working on this order")
    return conflict(
        "claimed_by_other", message, structured,
        claimed_by=order.claimed_by, claimed_by_name=name,
        claimed_until=order.claimed_until.isoformat() if order.claimed_until else None,
    )


def already_resolved_error(order: Order, structured: bool) -> HTTPException:
    return conflict(
        "already_resolved", "This order is no longer waiting for confirmation", structured,
        order_status=order.status.value, queue_state=order.queue_state,
    )


def _attempt_fields(db: Session, order: Order) -> dict:
    """No-answer count so far (D6) and the merchant's limit, for the call screen's counter."""
    from app.models.merchant import Merchant
    merchant = db.get(Merchant, order.merchant_id)
    return {
        "attempt_count": order.attempt_count or 0,
        "max_attempts": (merchant.confirmation_max_attempts if merchant else None) or 4,
    }


def _scope(db: Session, api_key: ApiKey, store_id: str | None) -> queue.QueueScope:
    return queue.QueueScope(
        merchant_id=api_key.merchant_id, environment=api_key.environment,
        store_id=requested_store_id(db, api_key, store_id),
    )


def _scoped_order(db: Session, api_key: ApiKey, order_id: str, store_id: str | None) -> Order:
    try:
        parsed = UUID(order_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail="Order not found") from exc
    selected_store = requested_store_id(db, api_key, store_id)
    query = db.query(Order).filter(
        Order.id == parsed, Order.merchant_id == api_key.merchant_id, Order.environment == api_key.environment,
    )
    if selected_store is not None:
        query = query.filter(Order.store_id == selected_store)
    order = query.first()
    if order is None:
        raise HTTPException(status_code=404, detail="Order not found")
    return order


def _last_outcomes(db: Session, ids: list[UUID]) -> dict[UUID, str]:
    latest: dict[UUID, str] = {}
    if not ids:
        return latest
    for order_id, outcome in (
        db.query(OrderConfirmationAttempt.order_id, OrderConfirmationAttempt.outcome)
        .filter(OrderConfirmationAttempt.order_id.in_(ids))
        .order_by(OrderConfirmationAttempt.created_at.desc())
        .all()
    ):
        latest.setdefault(order_id, outcome)
    return latest


def _item(order: Order, last_outcome: str | None, now: datetime, actor_id: str | None = None) -> QueueItem:
    assessment = max(order.risk_assessments, key=lambda a: a.created_at) if order.risk_assessments else None
    address = order.address_identifier
    active = queue.claim_is_active(order, now)
    return QueueItem(
        order_id=str(order.id),
        external_order_id=order.external_order_id,
        customer_name=f"{order.first_name} {order.last_name}".strip(),
        phone=order.phone_identifier.phone if order.phone_identifier else None,
        wilaya=address.wilaya if address else None,
        total_amount=order.total_amount,
        decision=assessment.decision.value if assessment else None,
        risk_score=assessment.score if assessment else None,
        attempt_count=order.attempt_count or 0,
        callback_at=order.callback_at,
        assigned_to=order.assigned_to,
        claimed_by=order.claimed_by if active else None,
        claimed_by_name=queue.claimer_name(order) if active else None,
        claimed_by_me=active and actor_id is not None and order.claimed_by == actor_id,
        last_outcome=last_outcome,
        last_attempt_at=order.last_attempt_at,
        created_at=order.created_at,
    )


@router.get("", response_model=QueuePage)
def get_queue(
    request: Request,
    scope: str = Query(default="all", pattern="^(all|mine|unreachable|scheduled)$"),
    limit: int = Query(default=50, ge=1, le=200),
    store_id: str | None = Query(default=None),
    db: Session = Depends(get_database),
    api_key: ApiKey = Depends(require_api_scope("orders:read")),
):
    actor = get_actor(request, api_key)
    queue_scope = _scope(db, api_key, store_id)
    now = queue.utcnow()
    orders = (
        queue.scoped_query(db, queue_scope, scope, actor, now)
        .options(joinedload(Order.phone_identifier), joinedload(Order.address_identifier),
                 selectinload(Order.risk_assessments))
        .limit(limit)
        .all()
    )
    outcomes = _last_outcomes(db, [order.id for order in orders])
    return QueuePage(
        data=[_item(order, outcomes.get(order.id), now, actor.id) for order in orders],
        counts=queue.counts(db, queue_scope, actor, now),
    )


class NextRequest(BaseModel):
    """Optional body: orders to skip for this pick only (the one the agent just finished)."""
    exclude: list[UUID] = Field(default_factory=list, max_length=20)


@router.post("/next")
def claim_next(
    request: Request,
    body: NextRequest | None = None,
    store_id: str | None = Query(default=None),
    db: Session = Depends(get_database),
    api_key: ApiKey = Depends(require_api_scope("orders:write")),
):
    actor = get_actor(request, api_key)
    claimed = queue.claim_next(db, _scope(db, api_key, store_id), actor, exclude=body.exclude if body else ())
    if claimed is None:
        db.rollback()
        return Response(status_code=status.HTTP_204_NO_CONTENT)
    db.commit()
    order_id, until = claimed
    order = db.get(Order, order_id)
    return {"order_id": str(order_id), "claimed_until": until, **_attempt_fields(db, order)}


@orders_router.post("/{order_id}/claim")
def claim_order(
    order_id: str,
    request: Request,
    store_id: str | None = Query(default=None),
    db: Session = Depends(get_database),
    api_key: ApiKey = Depends(require_api_scope("orders:write")),
):
    actor = get_actor(request, api_key)
    order = _scoped_order(db, api_key, order_id, store_id)
    until = queue.try_claim(db, order.id, actor)
    if until is None:
        db.rollback()
        db.refresh(order)
        if queue.is_resolved(order):
            raise already_resolved_error(order, in_workspace(request))
        raise claimed_by_other_error(order, in_workspace(request))
    db.commit()
    return {"order_id": str(order.id), "claimed_by": actor.id, "claimed_until": until, **_attempt_fields(db, order)}


@orders_router.delete("/{order_id}/claim", status_code=status.HTTP_204_NO_CONTENT)
def release_order_claim(
    order_id: str,
    request: Request,
    store_id: str | None = Query(default=None),
    db: Session = Depends(get_database),
    api_key: ApiKey = Depends(require_api_scope("orders:write")),
):
    actor = get_actor(request, api_key)
    order = _scoped_order(db, api_key, order_id, store_id)
    if queue.claimed_by_other(order, actor):
        raise claimed_by_other_error(order, in_workspace(request))
    queue.release_claim(db, order.id, actor)
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@orders_router.put("/{order_id}/assignee")
def set_assignee(
    order_id: str,
    data: AssigneeUpdate,
    request: Request,
    store_id: str | None = Query(default=None),
    db: Session = Depends(get_database),
    api_key: ApiKey = Depends(require_api_scope("orders:write")),
):
    order = _scoped_order(db, api_key, order_id, store_id)
    if queue.is_resolved(order):
        raise already_resolved_error(order, in_workspace(request))
    order.assigned_to = data.assigned_to
    db.commit()
    return {"order_id": str(order.id), "assigned_to": order.assigned_to}
