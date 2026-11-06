"""Single entry point for merchant dashboard notifications.

Every place that wants to tell a merchant something calls :func:`notify`, so
severity values, categories and de-duplication behave the same everywhere.
Notifications join the caller's transaction (``db.add`` only, never a commit)
so an alert is never shown for work that rolled back.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from uuid import UUID

from sqlalchemy.orm import Session

from app.models.notification import Notification

logger = logging.getLogger(__name__)

SEVERITIES = ("info", "success", "warning", "error", "critical")

# Category -> notification_type prefixes. The API filters with these and the
# dashboard groups by them; a type that matches nothing falls under "system".
CATEGORIES: dict[str, tuple[str, ...]] = {
    "orders": ("order.",),
    "shipping": ("shipment.",),
    "inventory": ("inventory.",),
    "integrations": ("integration.", "webhook."),
    "account": ("security.", "usage.", "store."),
}


def category_for(notification_type: str) -> str:
    for name, prefixes in CATEGORIES.items():
        if notification_type.startswith(prefixes):
            return name
    return "system"


def _as_text(value: str | UUID | None) -> str | None:
    return str(value) if value is not None else None


def notify(
    db: Session,
    *,
    merchant_id: UUID,
    environment: str,
    kind: str,
    title: str,
    message: str,
    severity: str = "info",
    store_id: UUID | None = None,
    resource_type: str | None = None,
    resource_id: str | UUID | None = None,
    metadata: dict | None = None,
    dedupe: bool | timedelta = False,
) -> Notification | None:
    """Queue a notification in the current transaction.

    ``dedupe=True`` skips the alert when one of the same type already exists
    for the same resource; a ``timedelta`` limits that check to the window, so
    a recurring problem (e.g. low stock) alerts again once the window passes.
    Returns ``None`` when the alert was de-duplicated.
    """
    if severity not in SEVERITIES:
        logger.warning("Unknown notification severity %r for %s; using info", severity, kind)
        severity = "info"
    resource_key = _as_text(resource_id)
    if dedupe:
        db.flush()  # make alerts added earlier in this transaction visible
        query = db.query(Notification.id).filter(
            Notification.merchant_id == merchant_id,
            Notification.environment == environment,
            Notification.notification_type == kind,
            Notification.resource_id == resource_key if resource_key is not None else Notification.resource_id.is_(None),
        )
        if store_id is not None:
            query = query.filter(Notification.store_id == store_id)
        if isinstance(dedupe, timedelta):
            query = query.filter(Notification.created_at >= datetime.now(timezone.utc) - dedupe)
        if query.first() is not None:
            return None
    item = Notification(
        merchant_id=merchant_id,
        store_id=store_id,
        environment=environment,
        notification_type=kind[:80],
        severity=severity,
        title=title[:180],
        message=message[:2000],
        resource_type=resource_type,
        resource_id=resource_key,
        metadata_json=metadata,
    )
    db.add(item)
    return item
