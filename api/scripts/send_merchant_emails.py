"""Email billing and quota alerts to the merchant owner, once each.

Run by the compose webhook-worker loop. Two steps:
1. Hourly sweep of paid plans so "plan ends soon" / "plan ended" alerts exist even for
   merchants who do not open the dashboard or receive orders.
2. Email every unsent alert of an emailed kind (newest few days only).
"""
from __future__ import annotations

import logging
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import UUID

from sqlalchemy import select

from app.core import billing_plans
from app.db.database import SessionLocal
from app.models.billing import BillingPayment
from app.models.merchant import Merchant
from app.models.notification import Notification
from app.services import usage_service
from app.services.email import merchant_emails

logger = logging.getLogger("ordium.merchant_emails")
BATCH_SIZE = 20
MAX_AGE = timedelta(days=3)
SWEEP_EVERY_SECONDS = 3600
SWEEP_STAMP = Path("/tmp/merchant_emails_sweep.ts")


def _sweep_due() -> bool:
    try:
        return time.time() - float(SWEEP_STAMP.read_text()) >= SWEEP_EVERY_SECONDS
    except (OSError, ValueError):
        return True


def sweep_plans() -> int:
    """Raise plan_ending / plan_ended alerts for every paid plan (the alerts de-duplicate)."""
    touched = 0
    with SessionLocal() as db:
        now = datetime.now(timezone.utc)
        ids = db.scalars(select(Merchant.id).where(Merchant.plan_code != billing_plans.FREE_PLAN_CODE)).all()
        for merchant_id in ids:
            merchant = db.query(Merchant).filter(Merchant.id == merchant_id).with_for_update().one()
            if not usage_service.expire_plan_if_due(db, merchant, now):
                usage_service._renewal_reminder(db, merchant, now)
            db.commit()
            touched += 1
    try:
        SWEEP_STAMP.write_text(str(time.time()))
    except OSError:
        pass
    return touched


def _payment(db, notification: Notification) -> BillingPayment | None:
    if notification.resource_type != "billing_payment" or not notification.resource_id:
        return None
    try:
        return db.get(BillingPayment, UUID(notification.resource_id))
    except ValueError:
        return None


def send_pending() -> int:
    sent = 0
    with SessionLocal() as db:
        now = datetime.now(timezone.utc)
        due = db.scalars(
            select(Notification)
            .where(Notification.emailed_at.is_(None), Notification.environment == "live",
                   Notification.notification_type.in_(merchant_emails.EMAIL_KINDS),
                   Notification.created_at >= now - MAX_AGE)
            .order_by(Notification.created_at)
            .limit(BATCH_SIZE)
            .with_for_update(skip_locked=True)
        ).all()
        for notification in due:
            merchant = db.get(Merchant, notification.merchant_id)
            email = merchant_emails.render(notification.notification_type, notification.metadata_json or {},
                                           payment=_payment(db, notification))
            if merchant is None or not merchant.email or email is None:
                notification.emailed_at = now  # nothing to send; never retry
                continue
            try:
                merchant_emails.send(merchant.email, email)
            except merchant_emails.EmailDeliveryError:
                logger.warning("merchant email delivery failed kind=%s; retrying next run", notification.notification_type)
                break  # SMTP trouble: keep the rest for the next loop
            notification.emailed_at = datetime.now(timezone.utc)
            db.commit()  # one row at a time: a crash never re-sends what already went out
            sent += 1
        db.commit()
    return sent


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    if not merchant_emails.email_configured():
        return
    if _sweep_due():
        sweep_plans()
    sent = send_pending()
    if sent:
        logger.info("merchant emails sent=%s", sent)


if __name__ == "__main__":
    main()
