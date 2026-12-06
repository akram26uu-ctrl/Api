"""Queueing and applying language-model reviews.

The rules engine scores the order first and answers the store at once. A
review row is queued in the same transaction; the worker sends the order's
context to the model and stores its verdict. In the merchant's "shadow" mode
the verdict is advice shown next to the order; in "active" mode it becomes
the order's final score and decision.

Above the model in every mode: the merchant's own phone block/trust list
(their explicit decision), and any failure or lateness of the model (the
rules' decision stands).
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models.enums import OrderStatus, RiskDecision, RiskEventType
from app.models.merchant import Merchant
from app.models.order import Order
from app.models.risk_assessment import RiskAssessment
from app.models.risk_event import RiskEvent
from app.models.risk_feature_snapshot import RiskFeatureSnapshot
from app.models.risk_model import AIReview

logger = logging.getLogger("ordium.ai_review")

MAX_ATTEMPTS = 4
BACKOFF_BASE_SECONDS = 20
PROCESSING_LEASE_SECONDS = 180
# Several orders of one burst each re-queue the earlier ones: wait for the
# burst to settle so the model reads it once.
REQUEUE_DEBOUNCE_SECONDS = 45
PROVIDER_PAUSE_SECONDS = 120

_MERCHANT_DECIDED = frozenset({RiskEventType.PHONE_BLOCKLISTED, RiskEventType.PHONE_TRUSTLISTED})
_SEVERITY = {RiskDecision.ALLOW: 0, RiskDecision.REVIEW: 1, RiskDecision.REJECT: 2}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _aware(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value


def enabled() -> bool:
    return bool(settings.ai_review_enabled and settings.ai_review_api_key)


def _merchant_listed(db: Session, order: Order) -> bool:
    """The merchant put this phone on their block or trust list."""
    if order.phone_identifier_id is None:
        return False
    from app.models.phone_identifier import PhoneIdentifier
    from app.models.phone_list_entry import PhoneListEntry
    return db.scalar(
        select(PhoneListEntry.id)
        .join(PhoneIdentifier, PhoneIdentifier.phone == PhoneListEntry.phone)
        .where(PhoneIdentifier.id == order.phone_identifier_id, PhoneListEntry.merchant_id == order.merchant_id)
    ) is not None


def enqueue_review(db: Session, order: Order, assessment: RiskAssessment, mode: str | None,
                   *, requeue: bool = False) -> AIReview | None:
    """Queue (or re-queue) a review for ``order``. Only live orders: test
    traffic would spend the model quota on synthetic data."""
    if not enabled() or mode not in ("shadow", "active") or order.environment != "live":
        return None
    types = {event.event_type for event in assessment.events}
    if types & _MERCHANT_DECIDED:
        return None
    # A proven buyer with a clean order: the model has nothing to add.
    if assessment.score == 0 and RiskEventType.TRUSTED_CUSTOMER_HISTORY in types:
        return None
    now = _now()
    review = db.scalar(select(AIReview).where(AIReview.order_id == order.id).with_for_update())
    if review is None:
        review = AIReview(order_id=order.id, merchant_id=order.merchant_id, environment=order.environment,
                          mode=mode, generation=1, queued_at=now)
        db.add(review)
    else:
        review.generation = (review.generation or 0) + 1
        review.queued_at = now
    review.status = "queued"
    review.mode = mode
    review.attempts = 0
    review.next_attempt_at = now + timedelta(seconds=REQUEUE_DEBOUNCE_SECONDS) if requeue else None
    review.last_error = None
    review.applied = False
    db.flush()
    return review


def awaiting_verdict_condition(now: datetime):
    """SQL: an active-mode verdict for ``Shipment.order_id`` is still expected.
    Keeps a parcel from leaving before the final decision; after the timeout
    the rules' decision stands and the shipment goes."""
    from app.models.shipment import Shipment
    cutoff = now - timedelta(minutes=settings.ai_review_decision_timeout_minutes)
    return (
        select(AIReview.id)
        .where(
            AIReview.order_id == Shipment.order_id,
            AIReview.mode == "active",
            AIReview.status.in_(("queued", "processing")),
            AIReview.queued_at > cutoff,
        )
        .exists()
    )


def _late(review: AIReview, now: datetime) -> bool:
    return now - _aware(review.queued_at) > timedelta(minutes=settings.ai_review_decision_timeout_minutes)


def mark_failed(db: Session, review: AIReview, reason: str, *, now: datetime | None = None) -> None:
    """Retry later with backoff; give up after MAX_ATTEMPTS or once the
    decision timeout has passed in active mode (the rules' decision stands)."""
    now = now or _now()
    review.last_error = reason[:255]
    if review.attempts >= MAX_ATTEMPTS or (review.mode == "active" and _late(review, now)):
        review.status = "failed"
        review.next_attempt_at = None
    else:
        review.status = "queued"
        review.next_attempt_at = now + timedelta(seconds=BACKOFF_BASE_SECONDS * (2 ** max(0, review.attempts - 1)))
    db.flush()


def pause_queue(db: Session, review: AIReview, reason: str, *, now: datetime | None = None) -> None:
    """The provider refuses every call: give the attempt back and hold the whole queue."""
    now = now or _now()
    until = now + timedelta(seconds=PROVIDER_PAUSE_SECONDS)
    review.status = "queued"
    review.attempts = max(0, review.attempts - 1)
    review.last_error = reason[:255]
    review.next_attempt_at = until
    db.flush()
    db.execute(
        update(AIReview)
        .where(AIReview.status == "queued",
               (AIReview.next_attempt_at.is_(None)) | (AIReview.next_attempt_at < until))
        .values(next_attempt_at=until)
    )
    db.flush()


def _shipment_left(db: Session, order_id) -> bool:
    from app.models.shipment import Shipment
    return db.scalar(
        select(Shipment.id).where(Shipment.order_id == order_id,
                                  Shipment.status.not_in(("pending_dispatch", "cancelled")))
    ) is not None


def apply_result(db: Session, review_id, claimed_generation: int, seen: tuple[int, str], result) -> bool:
    """Store the verdict; in active mode make it the order's final decision.

    ``seen`` is the (score, decision) the model was shown. Everything is
    re-read under row locks: the model call takes seconds, and the order,
    its assessment or the review may have changed meanwhile.
    Returns True when the order's score/decision was changed."""
    review = db.query(AIReview).filter(AIReview.id == review_id).with_for_update().populate_existing().one()
    if review.generation != claimed_generation or review.status != "processing":
        return False  # re-queued while the model was answering: the newer request wins
    order = db.query(Order).filter(Order.id == review.order_id).with_for_update().populate_existing().first()
    assessment = (
        db.query(RiskAssessment).filter(RiskAssessment.order_id == review.order_id)
        .order_by(RiskAssessment.created_at.desc()).with_for_update().populate_existing().first()
    )
    verdict = result.verdict
    review.model = (result.model or settings.ai_review_model)[:100]
    review.prompt_tokens, review.completion_tokens = result.prompt_tokens, result.completion_tokens
    review.latency_ms = result.latency_ms
    review.next_attempt_at = None
    review.last_error = None
    if order is None or assessment is None:
        review.status = "skipped"
        db.flush()
        return False
    if (assessment.score, assessment.decision.value) != seen:
        # The rules re-scored the order during the call: this verdict judged
        # an older picture. Ask again (on_reassessed normally re-queues too).
        review.result = verdict.model_dump()
        review.status = "queued"
        review.generation += 1
        review.queued_at = _now()
        review.next_attempt_at = review.queued_at + timedelta(seconds=REQUEUE_DEBOUNCE_SECONDS)
        db.flush()
        return False

    from app.repositories.risk_profile_repository import RiskProfileRepository
    from app.services.risk_service import RiskService
    profile = RiskProfileRepository(db).get_by_merchant_id(order.merchant_id)
    max_score = int(profile.max_score) if profile is not None else 100
    final_score = max(0, min(int(verdict.score), max_score))
    # The decision follows the merchant's thresholds, like every other score.
    decision = RiskDecision(RiskService.decision_for_score(
        final_score,
        int(profile.review_threshold) if profile is not None else 50,
        int(profile.reject_threshold) if profile is not None else 80,
    ))
    rules_score, rules_decision = assessment.score, assessment.decision
    review.rules_score, review.rules_decision = rules_score, rules_decision.value
    now = _now()
    final = (
        review.mode == "active"
        and order.status == OrderStatus.PENDING
        and not _late(review, now)
        and not _shipment_left(db, order.id)
        and not _merchant_listed(db, order)
    )
    merchant = db.get(Merchant, order.merchant_id)
    shown = decision
    if final and merchant is not None and getattr(merchant, "is_shadow_mode_enabled", False) and decision is RiskDecision.REJECT:
        shown = RiskDecision.REVIEW  # the merchant's shadow mode never blocks, whoever decides
    summary = {
        "rules_score": rules_score, "rules_decision": rules_decision.value,
        "final_score": final_score, "decision": shown.value, "model_decision": verdict.decision,
        "action": verdict.action, "reasons": list(verdict.reasons), "confidence": verdict.confidence,
        "model": review.model, "mode": "active" if final else "shadow",
    }
    others = [e for e in assessment.events if e.event_type is not RiskEventType.AI_REVIEW]
    # The impact is what the model changed relative to the rules' raw
    # (capped, unclamped) total, so stored events replay to the stored score.
    raw_rules, _ = RiskService._apply_group_caps(others)
    assessment.events = others + [
        RiskEvent(event_type=RiskEventType.AI_REVIEW,
                  score_impact=(final_score - raw_rules) if final else 0,
                  event_data=summary)
    ]
    snapshot = assessment.feature_snapshot
    stored = dict(snapshot.features or {}) if snapshot is not None else {}
    stored["ai_review"] = summary
    if final:
        stored.setdefault("original_assessment", {"score": rules_score, "decision": rules_decision.value})
    if snapshot is None:
        assessment.feature_snapshot = RiskFeatureSnapshot(schema_version="features-business-context-v3", features=stored)
    else:
        snapshot.features = stored
    review.result = verdict.model_dump()
    review.status = "done"
    review.applied = final
    if not final:
        db.flush()
        return False

    assessment.score = final_score
    assessment.decision = decision
    db.flush()

    # Same side effects as any change of an open order's decision. A verdict
    # that lowers the decision never releases a held parcel by itself; the
    # merchant sees the recommendation and approves.
    from app.services.order_service import OrderService
    from app.services.risk_service import Reassessment, RiskResult
    OrderService(db).on_reassessed(
        Reassessment(
            order=order, previous_score=rules_score, previous_decision=rules_decision,
            result=RiskResult(score=final_score, decision=decision, assessment=assessment, events=list(assessment.events)),
        ),
        merchant, order, reason="ai",
    )
    db.flush()
    return True


def is_escalation(previous: RiskDecision, new: RiskDecision) -> bool:
    return _SEVERITY[new] > _SEVERITY[previous]
