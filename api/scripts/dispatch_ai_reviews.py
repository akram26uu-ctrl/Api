"""Language-model order reviews (worker).

Run periodically (the compose webhook-worker loop calls it, before shipment
dispatch). Claims queued reviews one at a time, sends the order's context to
the model and applies the verdict; failures retry with backoff and never
block anything: the rules' decision stands.
"""
from __future__ import annotations

import logging
import time
from datetime import datetime, timedelta, timezone

from sqlalchemy import or_, select

from app.core.config import settings
from app.db.database import SessionLocal
from app.models.order import Order
from app.models.risk_model import AIReview
from app.repositories.risk_assessment_repository import RiskAssessmentRepository
from app.services.ai_review import service
from app.services.ai_review.client import AIProviderDown, AIReviewUnavailable, build_client
from app.services.ai_review.context import build_context

logger = logging.getLogger("ordium.ai_review")
BATCH_SIZE = 20
# Wall-clock budget per worker-loop pass.
BATCH_SECONDS = 60.0


def _claim_one(db) -> AIReview | None:
    now = datetime.now(timezone.utc)
    stale = now - timedelta(seconds=service.PROCESSING_LEASE_SECONDS)
    stmt = select(AIReview).where(
        or_(
            (AIReview.status == "queued") & or_(AIReview.next_attempt_at.is_(None), AIReview.next_attempt_at <= now),
            (AIReview.status == "processing") & (AIReview.processing_started_at <= stale),
        )
    ).order_by(AIReview.created_at.asc()).limit(1)
    if db.bind.dialect.name == "postgresql":
        stmt = stmt.with_for_update(skip_locked=True)
    review = db.scalar(stmt)
    if review is None:
        return None
    review.status = "processing"
    review.processing_started_at = now
    review.attempts += 1
    db.commit()
    db.refresh(review)
    return review


def review_once(client) -> bool:
    """Review one queued order. Returns False when there is nothing to do or
    the provider is refusing calls (the batch should stop)."""
    db = SessionLocal()
    try:
        review = _claim_one(db)
        if review is None:
            return False
        review_id, generation = review.id, review.generation
        order = db.get(Order, review.order_id)
        assessment = RiskAssessmentRepository(db).get_latest_for_order(review.order_id) if order is not None else None
        if order is None or assessment is None:
            review.status = "skipped"
            review.last_error = "order_or_assessment_missing"
            db.commit()
            return True
        try:
            context = build_context(db, order, assessment, send_pii=settings.ai_review_send_pii)
            seen = (assessment.score, assessment.decision.value)
            db.commit()  # no open transaction while waiting for the model
            result = client.review(context)
        except AIProviderDown as exc:
            db.rollback()
            service.pause_queue(db, db.get(AIReview, review_id), str(exc))
            db.commit()
            logger.warning("AI review provider refused the call (%s); queue paused", exc)
            return False
        except AIReviewUnavailable as exc:
            db.rollback()
            service.mark_failed(db, db.get(AIReview, review_id), str(exc) or "unavailable")
            db.commit()
            return True
        except Exception as exc:  # never let one order kill the worker
            logger.exception("ai review failed for order %s", review.order_id)
            db.rollback()
            service.mark_failed(db, db.get(AIReview, review_id), type(exc).__name__)
            db.commit()
            return True
        try:
            service.apply_result(db, review_id, generation, seen, result)
            db.commit()
        except Exception as exc:
            logger.exception("applying ai review failed for order %s", order.id)
            db.rollback()
            service.mark_failed(db, db.get(AIReview, review_id), f"apply:{type(exc).__name__}")
            db.commit()
        return True
    finally:
        db.close()


def run_batch(client=None, *, budget_seconds: float = BATCH_SECONDS) -> int:
    """Reviews until the queue is empty, BATCH_SIZE is reached or the time
    budget is spent: the same worker loop also sends WhatsApp messages and
    dispatches shipments, which must not wait behind the model."""
    client = client or build_client()
    if client is None:
        return 0
    deadline = time.monotonic() + budget_seconds
    done = 0
    for _ in range(BATCH_SIZE):
        if not review_once(client):
            break
        done += 1
        if time.monotonic() > deadline:
            break
    return done


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    count = run_batch()
    if count:
        logger.info("AI review worker processed %s order(s)", count)
