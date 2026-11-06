from datetime import datetime, timezone
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import and_, func, or_
from sqlalchemy.orm import Query as OrmQuery, Session

from app.api.dependencies import get_database, require_api_scope
from app.api.store_scope import requested_store_id
from app.models.api_key import ApiKey
from app.models.notification import Notification
from app.schemas.notification import NotificationPage, NotificationResponse, NotificationSummary
from app.services.notification_service import CATEGORIES, SEVERITIES, category_for

router = APIRouter(prefix="/notifications", tags=["Notifications"])

# "Needs attention" in the dashboard: everything that is not purely informational.
ACTIONABLE = ("warning", "error", "critical")


def _serialize(item: Notification) -> NotificationResponse:
    return NotificationResponse(
        id=str(item.id),
        environment=item.environment,
        store_id=str(item.store_id) if item.store_id else None,
        notification_type=item.notification_type,
        category=category_for(item.notification_type),
        severity=item.severity,
        title=item.title,
        message=item.message,
        resource_type=item.resource_type,
        resource_id=item.resource_id,
        metadata=item.metadata_json,
        read_at=item.read_at,
        created_at=item.created_at,
    )


def _scoped(db: Session, current: ApiKey, store_id: str | None) -> OrmQuery:
    """Notifications of the key's merchant and environment.

    With a store selected, account-wide alerts (``store_id`` NULL, e.g. the
    monthly quota) are shown alongside that store's alerts.
    """
    selected_store = requested_store_id(db, current, store_id)
    query = db.query(Notification).filter(
        Notification.merchant_id == current.merchant_id,
        Notification.environment == current.environment,
    )
    if selected_store is not None:
        query = query.filter(or_(Notification.store_id == selected_store, Notification.store_id.is_(None)))
    return query


def _category_filter(category: str):
    if category == "system":
        known = [prefix for prefixes in CATEGORIES.values() for prefix in prefixes]
        return ~or_(*[Notification.notification_type.startswith(prefix) for prefix in known])
    return or_(*[Notification.notification_type.startswith(prefix) for prefix in CATEGORIES[category]])


@router.get("", response_model=NotificationPage)
def list_notifications(
    limit: int = Query(default=25, ge=1, le=100),
    unread_only: bool = Query(default=False),
    category: str | None = Query(default=None, description="orders, shipping, inventory, integrations, account or system"),
    severity: str | None = Query(default=None, description="A severity, or 'actionable' for warning and above"),
    cursor: str | None = Query(default=None, max_length=64, description="pagination.next_cursor of the previous page"),
    store_id: str | None = Query(default=None),
    db: Session = Depends(get_database),
    current: ApiKey = Depends(require_api_scope("orders:read")),
):
    base = _scoped(db, current, store_id)
    unread_count = base.filter(Notification.read_at.is_(None)).count()
    query = base
    if category:
        if category not in CATEGORIES and category != "system":
            raise HTTPException(422, "Unknown notification category")
        query = query.filter(_category_filter(category))
    if severity:
        if severity == "actionable":
            query = query.filter(Notification.severity.in_(ACTIONABLE))
        elif severity in SEVERITIES:
            query = query.filter(Notification.severity == severity)
        else:
            raise HTTPException(422, "Unknown notification severity")
    if unread_only:
        query = query.filter(Notification.read_at.is_(None))
    total = query.count()
    if cursor:
        # The cursor is the id of the last item already shown; compare against
        # its stored timestamp inside the database so formats always match.
        try:
            last_id = UUID(cursor)
        except ValueError as exc:
            raise HTTPException(422, "Invalid cursor") from exc
        last_created = db.query(Notification.created_at).filter(Notification.id == last_id).scalar_subquery()
        query = query.filter(or_(
            Notification.created_at < last_created,
            and_(Notification.created_at == last_created, Notification.id < last_id),
        ))
    rows = query.order_by(Notification.created_at.desc(), Notification.id.desc()).limit(limit + 1).all()
    items, has_more = rows[:limit], len(rows) > limit
    return NotificationPage(
        data=[_serialize(item) for item in items],
        unread_count=unread_count,
        pagination={
            "total": total,
            "limit": limit,
            "has_more": has_more,
            "next_cursor": str(items[-1].id) if has_more and items else None,
        },
    )


@router.get("/summary", response_model=NotificationSummary)
def notification_summary(
    store_id: str | None = Query(default=None),
    db: Session = Depends(get_database),
    current: ApiKey = Depends(require_api_scope("orders:read")),
):
    """Cheap unread counters for the header badge, polled while the dashboard is open."""
    unread = _scoped(db, current, store_id).filter(Notification.read_at.is_(None))
    by_category: dict[str, int] = {}
    for kind, count in unread.with_entities(Notification.notification_type, func.count(Notification.id)).group_by(
            Notification.notification_type):
        name = category_for(kind)
        by_category[name] = by_category.get(name, 0) + int(count)
    latest = unread.order_by(Notification.created_at.desc(), Notification.id.desc()).first()
    return NotificationSummary(
        unread_count=sum(by_category.values()),
        actionable_unread=unread.filter(Notification.severity.in_(ACTIONABLE)).count(),
        by_category=by_category,
        latest=_serialize(latest) if latest else None,
    )


@router.post("/read-all", response_model=dict)
def mark_all_notifications_read(
    category: str | None = Query(default=None),
    store_id: str | None = Query(default=None),
    db: Session = Depends(get_database),
    current: ApiKey = Depends(require_api_scope("orders:read")),
):
    query = _scoped(db, current, store_id).filter(Notification.read_at.is_(None))
    if category:
        if category not in CATEGORIES and category != "system":
            raise HTTPException(422, "Unknown notification category")
        query = query.filter(_category_filter(category))
    updated = query.update({Notification.read_at: datetime.now(timezone.utc)}, synchronize_session=False)
    db.commit()
    return {"updated": int(updated)}


@router.post("/{notification_id}/read", response_model=NotificationResponse)
def mark_notification_read(
    notification_id: UUID,
    store_id: str | None = Query(default=None),
    db: Session = Depends(get_database),
    current: ApiKey = Depends(require_api_scope("orders:read")),
):
    item = _scoped(db, current, store_id).filter(Notification.id == notification_id).first()
    if item is None:
        raise HTTPException(404, "Notification not found")
    if item.read_at is None:
        item.read_at = datetime.now(timezone.utc)
        db.commit()
        db.refresh(item)
    return _serialize(item)
