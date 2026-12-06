"""Language-model review: queueing, shadow vs active, guardrails, shipping gate."""
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient

from app.core.config import settings
from app.db.database import SessionLocal
from app.main import app
from app.models.enums import MerchantStatus, OrderStatus, RiskDecision, RiskEventType
from app.models.merchant import Merchant
from app.models.order import Order
from app.models.phone_list_entry import PhoneListEntry
from app.models.risk_model import AIReview
from app.models.shipment import Shipment
from app.repositories.risk_assessment_repository import RiskAssessmentRepository
from app.services.ai_review import service
from app.services.ai_review.client import AIReviewResult, AIReviewUnavailable, AIVerdict
from app.services.api_key_service import ApiKeyService
from app.services.risk_service import RiskService
from scripts import dispatch_ai_reviews

client = TestClient(app)


class FakeModel:
    def __init__(self, verdict=None, error=None):
        self.verdict, self.error, self.contexts = verdict, error, []

    def review(self, context):
        self.contexts.append(context)
        if self.error:
            raise AIReviewUnavailable(self.error)
        return AIReviewResult(verdict=self.verdict, model="fake-model", prompt_tokens=310, completion_tokens=60, latency_ms=900)


def _verdict(score, decision, action="confirm_by_call"):
    return AIVerdict(score=score, decision=decision, action=action, reasons=["سبب تجريبي"], confidence=0.8)


@pytest.fixture(autouse=True)
def _ai_enabled(monkeypatch):
    monkeypatch.setattr(settings, "ai_review_enabled", True)
    monkeypatch.setattr(settings, "ai_review_api_key", "test-key")
    db = SessionLocal()
    db.query(AIReview).delete()  # the worker claims the oldest row of any test
    db.commit()
    db.close()


def _key(db, mode):
    merchant = Merchant(name="AI", email=f"ai-{uuid4()}@ordium.local", status=MerchantStatus.ACTIVE)
    db.add(merchant)
    db.flush()
    _, raw = ApiKeyService(db).create_key(merchant=merchant, name="ai", environment="live")
    RiskService(db)._get_or_create_profile(merchant.id).ai_review_mode = mode
    db.commit()
    return merchant, {"Authorization": f"Bearer {raw}"}


def _post(headers, **extra):
    body = {
        "external_order_id": f"ai-{uuid4()}", "first_name": "Nadia", "last_name": "Cherif",
        "phone": f"0668{uuid4().int % 10**6:06d}", "wilaya": "Alger", "commune": "Bab Ezzouar",
        "address": "9 Rue Ali Boumendjel", "total_amount": "5400.00", "currency": "DZD",
    }
    body.update(extra)
    response = client.post("/api/v1/orders", json=body, headers=headers)
    assert response.status_code == 201, response.text
    return response.json()


def _state(db, order_id):
    db.expire_all()
    review = db.query(AIReview).filter_by(order_id=UUID(order_id)).one_or_none()
    return review, RiskAssessmentRepository(db).get_latest_for_order(UUID(order_id))


def test_order_is_answered_at_once_and_review_is_queued():
    db = SessionLocal()
    try:
        _, headers = _key(db, "shadow")
        body = _post(headers)
        assert body["risk"]["ai_review"] == "pending"
        review, _ = _state(db, body["order_id"])
        assert review.status == "queued" and review.mode == "shadow"
    finally:
        db.close()


def test_off_mode_and_disabled_feature_queue_nothing(monkeypatch):
    db = SessionLocal()
    try:
        _, headers = _key(db, "off")
        body = _post(headers)
        assert body["risk"].get("ai_review") is None and _state(db, body["order_id"])[0] is None
        monkeypatch.setattr(settings, "ai_review_enabled", False)
        _, headers = _key(db, "active")
        assert _state(db, _post(headers)["order_id"])[0] is None
    finally:
        db.close()


def test_shadow_verdict_is_advice_only():
    db = SessionLocal()
    try:
        _, headers = _key(db, "shadow")
        body = _post(headers)
        model = FakeModel(_verdict(88, "reject", "reject"))
        assert dispatch_ai_reviews.run_batch(model) == 1
        review, assessment = _state(db, body["order_id"])
        assert review.status == "done" and review.applied is False and review.prompt_tokens == 310
        assert assessment.score == body["risk"]["score"] and assessment.decision.value == body["risk"]["decision"]
        event = next(e for e in assessment.events if e.event_type is RiskEventType.AI_REVIEW)
        assert event.score_impact == 0 and event.event_data["mode"] == "shadow" and event.event_data["final_score"] == 88
        assert model.contexts[0]["r"]["score"] == body["risk"]["score"]
    finally:
        db.close()


def test_active_verdict_becomes_the_final_decision_and_holds_the_parcel():
    db = SessionLocal()
    try:
        _, headers = _key(db, "active")
        body = _post(headers)
        assert body["risk"]["decision"] == "allow"
        assert dispatch_ai_reviews.run_batch(FakeModel(_verdict(72, "review"))) == 1
        review, assessment = _state(db, body["order_id"])
        assert review.applied is True and review.rules_score == body["risk"]["score"]
        assert assessment.score == 72 and assessment.decision is RiskDecision.REVIEW
        event = next(e for e in assessment.events if e.event_type is RiskEventType.AI_REVIEW)
        assert event.score_impact == 72 - body["risk"]["score"] and event.event_data["mode"] == "active"
        assert assessment.feature_snapshot.features["original_assessment"]["decision"] == "allow"
        # Stored events still add up to the stored score.
        impacts = [(e.event_type, e.score_impact) for e in assessment.events]
        assert RiskService.score_event_impacts(impacts) == 72
        shipment = db.query(Shipment).filter(Shipment.order_id == assessment.order_id).one()
        assert shipment.hold_reason == "review"
    finally:
        db.close()


def test_merchant_block_list_is_never_reviewed():
    db = SessionLocal()
    try:
        merchant, headers = _key(db, "active")
        phone = f"0668{uuid4().int % 10**6:06d}"
        db.add(PhoneListEntry(merchant_id=merchant.id, phone=phone, list_type="block"))
        db.commit()
        body = _post(headers, phone=phone)
        assert body["risk"]["score"] == 100 and _state(db, body["order_id"])[0] is None
    finally:
        db.close()


def test_closed_order_gets_advice_but_is_not_changed():
    db = SessionLocal()
    try:
        _, headers = _key(db, "active")
        body = _post(headers)
        db.get(Order, UUID(body["order_id"])).status = OrderStatus.DELIVERED
        db.commit()
        dispatch_ai_reviews.run_batch(FakeModel(_verdict(90, "reject", "reject")))
        review, assessment = _state(db, body["order_id"])
        assert review.status == "done" and review.applied is False and assessment.score == body["risk"]["score"]
    finally:
        db.close()


def test_model_failure_retries_then_leaves_the_rules_decision():
    db = SessionLocal()
    try:
        _, headers = _key(db, "active")
        body = _post(headers)
        dispatch_ai_reviews.run_batch(FakeModel(error="timeout"))
        review, assessment = _state(db, body["order_id"])
        assert review.status == "queued" and review.attempts == 1 and review.next_attempt_at is not None
        assert assessment.score == body["risk"]["score"]
        review.attempts, review.next_attempt_at = service.MAX_ATTEMPTS - 1, None
        db.commit()
        dispatch_ai_reviews.run_batch(FakeModel(error="timeout"))
        review, assessment = _state(db, body["order_id"])
        assert review.status == "failed" and assessment.decision.value == body["risk"]["decision"]
    finally:
        db.close()


def test_shipment_waits_for_an_active_verdict_until_the_timeout():
    from sqlalchemy import select

    db = SessionLocal()
    try:
        _, headers = _key(db, "active")
        body = _post(headers)
        order_id = UUID(body["order_id"])
        merchant_id = db.get(Order, order_id).merchant_id
        store_id = db.get(Order, order_id).store_id
        shipment = Shipment(id=uuid4(), merchant_id=merchant_id, store_id=store_id, order_id=order_id, environment="live",
                            status="pending_dispatch", idempotency_key=str(uuid4()), cod_amount=5400,
                            delivery_type="home", allocations=[], meta={})
        db.add(shipment)
        db.commit()
        now = datetime.now(timezone.utc)

        def waiting(at):
            return db.scalar(select(Shipment.id).where(Shipment.id == shipment.id, service.awaiting_verdict_condition(at))) is not None

        assert waiting(now) is True
        assert waiting(now + timedelta(minutes=settings.ai_review_decision_timeout_minutes + 1)) is False
        dispatch_ai_reviews.run_batch(FakeModel(_verdict(5, "allow", "accept")))
        assert waiting(now) is False
    finally:
        db.close()


def test_rules_reassessment_requeues_the_review():
    db = SessionLocal()
    try:
        _, headers = _key(db, "active")
        phone = f"0668{uuid4().int % 10**6:06d}"
        first = _post(headers, phone=phone)
        dispatch_ai_reviews.run_batch(FakeModel(_verdict(0, "allow", "accept")))
        assert _state(db, first["order_id"])[0].status == "done"
        for i in range(4):  # a burst on the same phone raises the first order by the rules
            _post(headers, phone=phone, total_amount=f"{6000 + i}.00")
        review, assessment = _state(db, first["order_id"])
        assert assessment.score > 0 and review.status == "queued"
    finally:
        db.close()


# --------------------------------------------------------------- review fixes

def _claim_and_answer(db, order_id, verdict, mutate=None):
    """Run the worker, but change the world while 'the model is thinking'."""
    class Slow(FakeModel):
        def review(self, context):
            if mutate:
                mutate()
            return super().review(context)
    model = Slow(verdict)
    dispatch_ai_reviews.run_batch(model)
    return model


def test_requeue_during_the_call_discards_the_old_answer():
    db = SessionLocal()
    try:
        _, headers = _key(db, "active")
        body = _post(headers)
        order_id = UUID(body["order_id"])

        def requeue():
            other = SessionLocal()
            order = other.get(Order, order_id)
            service.enqueue_review(other, order, RiskAssessmentRepository(other).get_latest_for_order(order_id), "active", requeue=True)
            other.commit()
            other.close()

        _claim_and_answer(db, order_id, _verdict(90, "reject", "reject"), requeue)
        review, assessment = _state(db, body["order_id"])
        assert review.status == "queued" and review.generation == 2  # the newer request is still to run
        assert assessment.score == body["risk"]["score"]
    finally:
        db.close()


def test_rules_rescore_during_the_call_is_not_overwritten():
    db = SessionLocal()
    try:
        _, headers = _key(db, "active")
        body = _post(headers)
        order_id = UUID(body["order_id"])

        def rules_raise():
            other = SessionLocal()
            assessment = RiskAssessmentRepository(other).get_latest_for_order(order_id)
            assessment.score, assessment.decision = 85, RiskDecision.REJECT
            other.commit()
            other.close()

        _claim_and_answer(db, order_id, _verdict(5, "allow", "accept"), rules_raise)
        review, assessment = _state(db, body["order_id"])
        assert assessment.score == 85 and review.status == "queued" and review.applied is False
    finally:
        db.close()


def test_decision_follows_the_merchant_thresholds_not_the_model_label():
    db = SessionLocal()
    try:
        _, headers = _key(db, "active")
        body = _post(headers)
        dispatch_ai_reviews.run_batch(FakeModel(_verdict(20, "reject", "reject")))  # inconsistent answer
        review, assessment = _state(db, body["order_id"])
        assert assessment.score == 20 and assessment.decision is RiskDecision.ALLOW
        event = next(e for e in assessment.events if e.event_type is RiskEventType.AI_REVIEW)
        assert event.event_data["model_decision"] == "reject" and event.event_data["decision"] == "allow"
    finally:
        db.close()


def test_late_verdict_is_advice_only():
    db = SessionLocal()
    try:
        _, headers = _key(db, "active")
        body = _post(headers)
        review, _ = _state(db, body["order_id"])
        review.queued_at = datetime.now(timezone.utc) - timedelta(minutes=settings.ai_review_decision_timeout_minutes + 5)
        db.commit()
        dispatch_ai_reviews.run_batch(FakeModel(_verdict(90, "reject", "reject")))
        review, assessment = _state(db, body["order_id"])
        assert review.status == "done" and review.applied is False and assessment.score == body["risk"]["score"]
    finally:
        db.close()


def test_phone_blocked_after_queueing_wins_over_the_model():
    db = SessionLocal()
    try:
        merchant, headers = _key(db, "active")
        phone = f"0668{uuid4().int % 10**6:06d}"
        body = _post(headers, phone=phone)
        db.add(PhoneListEntry(merchant_id=merchant.id, phone=phone, list_type="trust"))
        db.commit()
        dispatch_ai_reviews.run_batch(FakeModel(_verdict(95, "reject", "reject")))
        review, assessment = _state(db, body["order_id"])
        assert review.applied is False and assessment.score == body["risk"]["score"]
    finally:
        db.close()


def test_provider_refusal_pauses_the_queue_without_spending_attempts():
    from app.services.ai_review.client import AIProviderDown

    class Refusing(FakeModel):
        def review(self, context):
            self.contexts.append(context)
            raise AIProviderDown("consent required")

    db = SessionLocal()
    try:
        _, headers = _key(db, "shadow")
        first, second = _post(headers), _post(headers)
        model = Refusing()
        assert dispatch_ai_reviews.run_batch(model) == 0 and len(model.contexts) == 1  # stopped at once
        for body in (first, second):
            review, _ = _state(db, body["order_id"])
            assert review.status == "queued" and review.attempts == 0 and review.next_attempt_at is not None
            assert review.last_error in (None, "consent required")
    finally:
        db.close()


def test_stored_events_replay_to_the_stored_score_even_when_rules_were_clamped():
    db = SessionLocal()
    try:
        _, headers = _key(db, "active")
        body = _post(headers)
        order_id = UUID(body["order_id"])
        assessment = RiskAssessmentRepository(db).get_latest_for_order(order_id)
        from app.models.risk_event import RiskEvent
        assessment.events = list(assessment.events) + [
            RiskEvent(event_type=RiskEventType.HIGH_CANCEL_RATE, score_impact=70, event_data={}),
            RiskEvent(event_type=RiskEventType.GLOBAL_PHONE_REPUTATION, score_impact=60, event_data={}),
        ]
        assessment.score, assessment.decision = 100, RiskDecision.REJECT  # raw 130, clamped
        db.commit()
        dispatch_ai_reviews.run_batch(FakeModel(_verdict(60, "review")))
        _, assessment = _state(db, body["order_id"])
        assert assessment.score == 60
        impacts = [(e.event_type, e.score_impact) for e in assessment.events]
        assert RiskService.score_event_impacts(impacts) == 60
    finally:
        db.close()


def test_lowering_decision_is_not_reported_as_an_escalation():
    from app.services.ai_review.service import is_escalation
    assert is_escalation(RiskDecision.ALLOW, RiskDecision.REVIEW)
    assert not is_escalation(RiskDecision.REJECT, RiskDecision.REVIEW)
    assert not is_escalation(RiskDecision.REVIEW, RiskDecision.REVIEW)


def test_batch_stops_at_its_time_budget():
    db = SessionLocal()
    try:
        _, headers = _key(db, "shadow")
        for _ in range(3):
            _post(headers)
        assert dispatch_ai_reviews.run_batch(FakeModel(_verdict(10, "allow", "accept")), budget_seconds=0) == 1
    finally:
        db.close()
