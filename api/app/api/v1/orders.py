from datetime import datetime, timezone
from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response, status
from sqlalchemy.orm import Session, joinedload, selectinload
from sqlalchemy import or_

from app.api.client_ip import get_client_ip
from app.api.dependencies import get_database, require_api_scope
from app.models.api_key import ApiKey
from app.schemas.order import OrderCreate, OrderResponse, OrderListPage, OrderListResponse, normalize_customer_ip
from app.services.order_service import OrderService
from app.services.customer_history import customer_history
from app.models.order import Order
from app.models.order_item import OrderItem
from app.models.phone_identifier import PhoneIdentifier
from app.core.dz_input import normalize_dz_phone
from app.models.risk_assessment import RiskAssessment
from app.api.store_scope import requested_store_id
from app.models.order_confirmation_attempt import OrderConfirmationAttempt
from app.schemas.order_confirmation import ConfirmationAttemptCreate
from app.schemas.order_edit import OrderEdit, OrderEditResponse
from app.services.order_edit_service import street_line


router = APIRouter(prefix="/orders", tags=["Orders"])


def _risk_response(order: Order):
    assessment = max(order.risk_assessments, key=lambda item: item.created_at) if order.risk_assessments else None
    if assessment is None:
        raise HTTPException(status_code=409, detail="Risk assessment is unavailable")

    snapshot = assessment.feature_snapshot.features if assessment.feature_snapshot is not None else {}
    identity_graph = snapshot.get("identity_graph") or {}
    business_context = snapshot.get("business_context") or {}
    return {
        "assessment_id": str(assessment.id),
        "score": assessment.score,
        "decision": assessment.decision,
        "model_version": assessment.model_version,
        "rules_version": assessment.rules_version,
        "risk_profile_version": assessment.risk_profile_version,
        "execution_time_ms": assessment.execution_time_ms,
        "explanation": {
            "risk_signal_count": len(assessment.events),
            "identity_cluster_size": int(identity_graph.get("identity_cluster_size") or 0),
            "identity_confidence": order.identity_confidence,
            "identity_match_reasons": order.identity_match_reasons or [],
            "business_context": business_context,
        },
        "events": [
            {"event_type": event.event_type, "score_impact": event.score_impact, "event_data": event.event_data}
            for event in assessment.events
        ],
    }

def _confirmation_summaries(db: Session, orders: list[Order]) -> dict:
    """Attempt count and latest outcome per order, in one query for the whole page,
    so the work queue can show which orders were already contacted."""
    if not orders:
        return {}
    from sqlalchemy import func
    ids = [order.id for order in orders]
    counts = dict(
        db.query(OrderConfirmationAttempt.order_id, func.count(OrderConfirmationAttempt.id))
        .filter(OrderConfirmationAttempt.order_id.in_(ids))
        .group_by(OrderConfirmationAttempt.order_id)
        .all()
    )
    latest: dict = {}
    for order_id, outcome in (
        db.query(OrderConfirmationAttempt.order_id, OrderConfirmationAttempt.outcome)
        .filter(OrderConfirmationAttempt.order_id.in_(ids))
        .order_by(OrderConfirmationAttempt.created_at.desc())
        .all()
    ):
        latest.setdefault(order_id, outcome)
    return {order_id: (counts.get(order_id, 0), latest.get(order_id)) for order_id in ids}


def _order_list_response(order: Order, confirmation: tuple[int, str | None] | None = None) -> OrderListResponse:
    address = order.address_identifier
    attempts, last_outcome = confirmation or (0, None)
    return OrderListResponse(
        order_id=str(order.id),
        external_order_id=order.external_order_id,
        status=order.status.value,
        environment=order.environment,
        store_id=str(order.store_id) if order.store_id else None,
        source=order.source or "api",
        data_origin=order.data_origin,
        total_amount=order.total_amount,
        currency=order.currency,
        first_name=order.first_name,
        last_name=order.last_name,
        phone=order.phone_identifier.phone if order.phone_identifier else None,
        ip_address=order.ip_address,
        user_agent=order.user_agent,
        created_at=order.created_at,
        outcome_status=order.outcome.outcome_status if order.outcome else None,
        wilaya=address.wilaya if address else None,
        commune=address.commune if address else None,
        address=order.address_text or street_line(address),
        delivery_type=order.delivery_type,
        stop_desk_id=order.stop_desk_id,
        confirmation_attempts=attempts,
        last_confirmation_outcome=last_outcome,
        edited_after_scoring=bool(order.edited_after_scoring),
        risk=_risk_response(order),
        items=[
            {
                "id": str(item.id), "product_name": item.product_name, "sku": item.sku,
                "product_category": item.product_category, "quantity": item.quantity,
                "unit_price": item.unit_price, "line_total": item.line_total,
            } for item in order.items
        ],
    )

def _filtered_orders_query(
    db: Session,
    api_key: ApiKey,
    *,
    decision: str | None,
    status_filter: str | None,
    search: str | None,
    store_id: str | None,
    created_from: datetime | None,
    created_to: datetime | None,
    source: str | None,
):
    """Merchant/environment/store-scoped order query with the dashboard filters.
    Shared by the list and the CSV export so both always show the same orders."""
    from app.models.enums import OrderStatus, RiskDecision

    selected_store = requested_store_id(db, api_key, store_id)
    query = db.query(Order).filter(Order.merchant_id == api_key.merchant_id, Order.environment == api_key.environment)
    if selected_store is not None:
        query = query.filter(Order.store_id == selected_store)
    if status_filter:
        normalized_status = status_filter.lower()
        if normalized_status not in {item.value for item in OrderStatus}:
            raise HTTPException(422, "Invalid status filter")
        query = query.filter(Order.status == OrderStatus(normalized_status))
    if decision:
        normalized = decision.lower()
        if normalized not in {"allow", "review", "reject"}:
            raise HTTPException(422, "Invalid decision filter")
        query = query.filter(Order.risk_assessments.any(RiskAssessment.decision == RiskDecision(normalized)))
    # Analytics drill-down: the same [created_from, created_to) window as the report.
    if created_from is not None:
        query = query.filter(Order.created_at >= created_from)
    if created_to is not None:
        query = query.filter(Order.created_at < created_to)
    if source:
        query = query.filter(Order.source == source.strip())
    if search and search.strip():
        term = search.strip()
        pattern = f"%{term}%"
        conditions = [
            Order.external_order_id.ilike(pattern),
            Order.first_name.ilike(pattern),
            Order.last_name.ilike(pattern),
            (Order.first_name + " " + Order.last_name).ilike(pattern),
            Order.ip_address.ilike(pattern),
            Order.items.any(OrderItem.product_name.ilike(pattern)),
        ]
        # Phones are stored in local 10-digit form; "+213 555 12", "0555-12" and
        # Arabic-Indic digits all reduce to the same digits before matching.
        phone_digits = normalize_dz_phone(term) if not any(ch.isalpha() for ch in term) else ""
        if len(phone_digits) >= 3:
            conditions.append(Order.phone_identifier.has(PhoneIdentifier.phone.like(f"%{phone_digits}%")))
        query = query.filter(or_(*conditions))
    return query


def _with_order_details(query):
    return query.options(
        joinedload(Order.phone_identifier),
        joinedload(Order.address_identifier),
        joinedload(Order.outcome),
        selectinload(Order.items),
        selectinload(Order.risk_assessments).selectinload(RiskAssessment.events),
        selectinload(Order.risk_assessments).selectinload(RiskAssessment.feature_snapshot),
    )


@router.get("", response_model=OrderListPage)
def list_orders(
    page: int = Query(default=1, ge=1),
    limit: int = Query(default=20, ge=1, le=100),
    decision: str | None = Query(default=None),
    status_filter: str | None = Query(default=None, alias="status"),
    search: str | None = Query(default=None, max_length=255),
    store_id: str | None = Query(default=None),
    sort: str = Query(default="newest", pattern="^(newest|risk)$"),
    created_from: datetime | None = Query(default=None),
    created_to: datetime | None = Query(default=None),
    source: str | None = Query(default=None, max_length=50),
    db: Session = Depends(get_database),
    api_key: ApiKey = Depends(require_api_scope("orders:read")),
):
    query = _filtered_orders_query(
        db, api_key, decision=decision, status_filter=status_filter, search=search, store_id=store_id,
        created_from=created_from, created_to=created_to, source=source,
    )
    total = query.count()
    if sort == "risk":
        # Work queue: riskiest first, then oldest waiting first so nothing ages unseen.
        from sqlalchemy import func, select
        top_score = (
            select(func.max(RiskAssessment.score))
            .where(RiskAssessment.order_id == Order.id)
            .correlate(Order)
            .scalar_subquery()
        )
        query = query.order_by(top_score.desc().nulls_last(), Order.created_at.asc())
    else:
        query = query.order_by(Order.created_at.desc())
    orders = _with_order_details(query).offset((page - 1) * limit).limit(limit).all()
    summaries = _confirmation_summaries(db, orders)
    return OrderListPage(data=[_order_list_response(order, summaries.get(order.id)) for order in orders], pagination={"total": total, "page": page, "limit": limit, "total_pages": (total + limit - 1) // limit if total else 1})


EXPORT_MAX_ROWS = 5000
_EXPORT_COLUMNS = (
    "order_number", "created_at", "customer_name", "phone", "wilaya", "commune", "amount", "currency",
    "status", "decision", "risk_score", "outcome", "source", "products",
)


def _csv_safe(value) -> str:
    """Spreadsheet apps execute cells starting with = + - @ (CSV injection);
    customer-typed names and products must never run as formulas."""
    text = "" if value is None else str(value)
    if text and text[0] in "=+-@\t\r":
        return "'" + text
    return text


@router.get("/export")
def export_orders(
    decision: str | None = Query(default=None),
    status_filter: str | None = Query(default=None, alias="status"),
    search: str | None = Query(default=None, max_length=255),
    store_id: str | None = Query(default=None),
    created_from: datetime | None = Query(default=None),
    created_to: datetime | None = Query(default=None),
    source: str | None = Query(default=None, max_length=50),
    db: Session = Depends(get_database),
    api_key: ApiKey = Depends(require_api_scope("orders:read")),
):
    """CSV of the orders matching the dashboard filters, newest first, capped at
    EXPORT_MAX_ROWS (X-Ordium-Export-Truncated: true when more matched)."""
    import csv
    import io

    query = _filtered_orders_query(
        db, api_key, decision=decision, status_filter=status_filter, search=search, store_id=store_id,
        created_from=created_from, created_to=created_to, source=source,
    )
    orders = (
        query.options(
            joinedload(Order.phone_identifier),
            joinedload(Order.address_identifier),
            joinedload(Order.outcome),
            selectinload(Order.items),
            selectinload(Order.risk_assessments),
        )
        .order_by(Order.created_at.desc())
        .limit(EXPORT_MAX_ROWS + 1)
        .all()
    )
    truncated = len(orders) > EXPORT_MAX_ROWS
    orders = orders[:EXPORT_MAX_ROWS]

    buffer = io.StringIO()
    # UTF-8 BOM: Excel otherwise opens Arabic names as mojibake.
    buffer.write("\ufeff")
    writer = csv.writer(buffer)
    writer.writerow(_EXPORT_COLUMNS)
    for order in orders:
        assessment = max(order.risk_assessments, key=lambda item: item.created_at) if order.risk_assessments else None
        address = order.address_identifier
        writer.writerow([_csv_safe(cell) for cell in (
            order.external_order_id,
            order.created_at.isoformat() if order.created_at else "",
            f"{order.first_name} {order.last_name}".strip(),
            order.phone_identifier.phone if order.phone_identifier else "",
            address.wilaya if address else "",
            address.commune if address else "",
            f"{order.total_amount:.2f}",
            order.currency,
            order.status.value,
            assessment.decision.value.upper() if assessment else "",
            assessment.score if assessment else "",
            order.outcome.outcome_status if order.outcome else "",
            order.source,
            " | ".join(f"{item.product_name} x{item.quantity}" for item in order.items),
        )])
    filename = f"ordium-orders-{datetime.now(timezone.utc):%Y%m%d-%H%M}.csv"
    return Response(
        content=buffer.getvalue().encode("utf-8"),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "X-Ordium-Export-Truncated": "true" if truncated else "false",
            "X-Ordium-Export-Rows": str(len(orders)),
        },
    )


@router.get("/{order_id}", response_model=OrderListResponse)
def get_order(order_id: str, store_id: str | None = Query(default=None), db: Session = Depends(get_database), api_key: ApiKey = Depends(require_api_scope("orders:read"))):
    from uuid import UUID
    try:
        parsed = UUID(order_id)
    except ValueError as exc:
        raise HTTPException(404, "Order not found") from exc
    selected_store = requested_store_id(db, api_key, store_id)
    order = db.query(Order).options(
        joinedload(Order.phone_identifier), joinedload(Order.address_identifier), joinedload(Order.outcome), selectinload(Order.items), selectinload(Order.risk_assessments).selectinload(RiskAssessment.events), selectinload(Order.risk_assessments).selectinload(RiskAssessment.feature_snapshot)
    ).filter(Order.id == parsed, Order.merchant_id == api_key.merchant_id, Order.environment == api_key.environment)
    if selected_store is not None:
        order = order.filter(Order.store_id == selected_store)
    order = order.first()
    if order is None:
        raise HTTPException(404, "Order not found")
    response = _order_list_response(order, _confirmation_summaries(db, [order]).get(order.id))
    response.customer_history = customer_history(db, order)
    return response

@router.patch("/{order_id}", response_model=OrderEditResponse)
def edit_order(
    order_id: str,
    data: OrderEdit,
    request: Request,
    store_id: str | None = Query(default=None),
    db: Session = Depends(get_database),
    api_key: ApiKey = Depends(require_api_scope("orders:write")),
):
    """Edit an order during confirmation (D14). 409 ``not_editable`` (with ``reason``)
    once it is past confirmation or its shipment left; 409 ``claimed_by_other``
    while another team member holds the claim."""
    from uuid import UUID
    from app.api.actor import get_actor
    from app.api.v1.confirmation_queue import claimed_by_other_error, conflict, in_workspace
    from app.services import confirmation_queue_service as queue
    from app.services.order_edit_service import OrderEditInvalid, OrderEditService, OrderNotEditable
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
    order = query.with_for_update().first()
    if order is None:
        raise HTTPException(status_code=404, detail="Order not found")
    actor = get_actor(request, api_key)
    workspace = in_workspace(request)
    now = queue.utcnow()
    if queue.claimed_by_other(order, actor, now):
        raise claimed_by_other_error(order, workspace)
    try:
        result = OrderEditService(db).apply(
            order, data, actor, api_key_id=api_key.id,
            request_id=getattr(request.state, "request_id", None), now=now,
        )
    except OrderNotEditable as exc:
        db.rollback()
        raise conflict("not_editable", exc.message, workspace, reason=exc.reason) from exc
    except OrderEditInvalid as exc:
        db.rollback()
        # The workspace UI shows the message next to the field it is about.
        detail = {"code": "invalid", "message": str(exc), "field": exc.field} if workspace else str(exc)
        raise HTTPException(status_code=422, detail=detail) from exc
    db.commit()
    body = get_order(str(parsed), store_id=store_id, db=db, api_key=api_key)
    return OrderEditResponse(**body.model_dump(), flags=result.flags)


@router.post("", response_model=OrderResponse, status_code=status.HTTP_201_CREATED)
def create_order(
    request: Request,
    data: OrderCreate,
    x_device_fingerprint: str | None = Header(default=None, alias="X-Device-Fingerprint", max_length=255),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key", max_length=255),
    x_ordium_store_id: str | None = Header(default=None, alias="X-Ordium-Store-ID", max_length=64),
    store_id: str | None = Query(default=None, max_length=64),
    x_simulation_ip: str | None = Header(default=None, alias="X-Simulation-IP", max_length=64),
    x_customer_ip: str | None = Header(default=None, alias="X-Customer-IP", max_length=64),
    db: Session = Depends(get_database),
    api_key: ApiKey = Depends(require_api_scope("orders:write")),
):
    # Risk IP = the shopper's IP supplied by the merchant (body `customer_ip`
    # or `X-Customer-IP`). The transport peer is the merchant's server and is
    # not a customer signal. Test keys may still simulate an IP.
    if data.customer_ip is None and x_customer_ip:
        try:
            data.customer_ip = normalize_customer_ip(x_customer_ip)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
    client_ip = data.customer_ip
    if api_key.environment == "test" and x_simulation_ip:
        client_ip = x_simulation_ip.strip()
    elif api_key.environment == "test" and client_ip is None:
        # Simulation/dashboard flows in test mode keep the previous behaviour.
        client_ip = get_client_ip(request)
    user_agent = request.headers.get("User-Agent")
    if user_agent is not None:
        user_agent = user_agent[:1000]

    try:
        # Dashboard requests carry the store in both the selector header and query
        # string. Prefer the explicit header, but accept the query fallback so
        # reverse proxies/gateways that strip custom headers cannot drop the store scope.
        requested_store = x_ordium_store_id or store_id
        selected_store = requested_store_id(db, api_key, requested_store)
        result = OrderService(db).create_order(
            merchant_id=api_key.merchant_id,
            api_key=api_key,
            store_id=selected_store,
            idempotency_key=idempotency_key,
            data=data,
            device_fingerprint=x_device_fingerprint,
            ip_address=client_ip,
            user_agent=user_agent,
            request_id=getattr(request.state, "request_id", None),
        )
    except ValueError as exc:
        status_code = status.HTTP_409_CONFLICT
        if str(exc) in {"Invalid Idempotency-Key", "Idempotency-Key was already used with a different request"}:
            status_code = 422
        elif str(exc) == "usage_quota_exceeded":
            status_code = 429
        raise HTTPException(status_code=status_code, detail=str(exc)) from exc

    return result.response_body


@router.get("/{order_id}/confirmation-attempts")
def list_confirmation_attempts(
    order_id: str,
    store_id: str | None = Query(default=None),
    db: Session = Depends(get_database),
    api_key: ApiKey = Depends(require_api_scope("orders:read")),
):
    from uuid import UUID
    try:
        parsed_order_id = UUID(order_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail="Order not found") from exc
    selected_store = requested_store_id(db, api_key, store_id)
    order_query = db.query(Order).filter(
        Order.id == parsed_order_id,
        Order.merchant_id == api_key.merchant_id,
        Order.environment == api_key.environment,
    )
    if selected_store is not None:
        order_query = order_query.filter(Order.store_id == selected_store)
    order = order_query.first()
    if order is None:
        raise HTTPException(status_code=404, detail="Order not found")
    attempts = db.query(OrderConfirmationAttempt).filter(
        OrderConfirmationAttempt.order_id == order.id,
        OrderConfirmationAttempt.merchant_id == api_key.merchant_id,
        OrderConfirmationAttempt.environment == api_key.environment,
    ).order_by(OrderConfirmationAttempt.created_at.desc()).limit(50).all()
    latest = order.status.value if order.status.value in {"confirmed", "cancelled"} else (attempts[0].outcome if attempts else "pending")
    from app.models.whatsapp_message import WhatsAppMessage
    auto = db.query(WhatsAppMessage).filter(WhatsAppMessage.order_id == order.id, WhatsAppMessage.kind == "confirmation").one_or_none()
    automatic = None if auto is None else {
        "channel": "whatsapp", "status": auto.status, "reply_outcome": auto.reply_outcome,
        "created_at": auto.created_at, "sent_at": auto.sent_at, "delivered_at": auto.delivered_at,
        "read_at": auto.read_at, "replied_at": auto.replied_at,
        "failed": auto.status == "failed",
    }
    return {"status": latest, "automatic": automatic, "data": [{
        "id": str(item.id), "order_id": str(item.order_id), "channel": item.channel,
        "outcome": item.outcome, "notes": item.notes, "created_at": item.created_at,
    } for item in attempts]}


@router.post("/{order_id}/confirmation-attempts", status_code=status.HTTP_201_CREATED)
def create_confirmation_attempt(
    order_id: str,
    data: ConfirmationAttemptCreate,
    request: Request,
    store_id: str | None = Query(default=None),
    db: Session = Depends(get_database),
    api_key: ApiKey = Depends(require_api_scope("orders:write")),
):
    from uuid import UUID
    from app.models.enums import OrderStatus
    try:
        parsed_order_id = UUID(order_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail="Order not found") from exc
    selected_store = requested_store_id(db, api_key, store_id)
    order_query = db.query(Order).filter(
        Order.id == parsed_order_id,
        Order.merchant_id == api_key.merchant_id,
        Order.environment == api_key.environment,
    ).with_for_update()
    if selected_store is not None:
        order_query = order_query.filter(Order.store_id == selected_store)
    order = order_query.first()
    if order is None:
        raise HTTPException(status_code=404, detail="Order not found")

    from app.api.actor import get_actor
    from app.api.v1.confirmation_queue import already_resolved_error, claimed_by_other_error, in_workspace
    from app.schemas.order_confirmation import CancelReasonCode
    from app.services import confirmation_queue_service as queue
    from app.services.confirmation_service import ConfirmationConflict, apply_confirmation
    actor = get_actor(request, api_key)
    workspace = in_workspace(request)
    now = queue.utcnow()
    # D12: while someone else's claim is valid, nobody else may record a result.
    if queue.claimed_by_other(order, actor, now):
        raise claimed_by_other_error(order, workspace)
    # The queue UI (opt-in header) learns the order was settled meanwhile, e.g. the
    # customer confirmed on WhatsApp. Everyone else keeps the ConfirmationConflict rules.
    if workspace and queue.is_resolved(order):
        raise already_resolved_error(order, workspace)
    if workspace and data.outcome == "cancelled" and data.reason_code is None:
        # D2: the queue workspace always asks for a reason; legacy clients may omit it.
        raise HTTPException(status_code=422, detail={
            "code": "reason_required", "message": "reason_code is required for a cancellation",
            "allowed": list(CancelReasonCode.__args__),
        })
    try:
        attempt = apply_confirmation(
            db, order, channel=data.channel, outcome=data.outcome,
            notes=data.notes, api_key_id=api_key.id, actor=actor,
            reason_code=data.reason_code, callback_at=data.callback_at,
            handle_seconds=data.handle_seconds, now=now,
        )
    except ConfirmationConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if order.claimed_by == actor.id and not queue.is_resolved(order):
        order.claimed_until = now + queue.CLAIM_TTL  # every save renews the claim (D12)
    db.commit()
    db.refresh(attempt)
    return {
        "id": str(attempt.id), "order_id": str(attempt.order_id),
        "channel": attempt.channel, "outcome": attempt.outcome,
        "notes": attempt.notes, "created_at": attempt.created_at,
        "reason_code": attempt.reason_code, "callback_at": attempt.callback_at,
    }
