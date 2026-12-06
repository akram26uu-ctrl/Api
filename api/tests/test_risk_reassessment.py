"""A burst is only visible from its later orders: when a new order shows risk,
the earlier open orders linked to it are scored again (never downwards)."""
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient

from app.db.database import SessionLocal
from app.main import app
from app.models.audit_log import AuditLog
from app.models.enums import MerchantStatus, OrderStatus, RiskDecision, RiskEventType
from app.models.merchant import Merchant
from app.models.order import Order
from app.models.shipment import Shipment
from app.repositories.risk_assessment_repository import RiskAssessmentRepository
from app.services.api_key_service import ApiKeyService

client = TestClient(app)


@pytest.fixture(autouse=True)
def _no_time_budget(monkeypatch):
    """Production stops re-scoring after REASSESS_BUDGET_SECONDS; a loaded
    test machine must not turn that into a flaky failure."""
    from app.services import risk_service
    monkeypatch.setattr(risk_service, "REASSESS_BUDGET_SECONDS", 30.0)


def _merchant_key(db):
    merchant = Merchant(name="Burst", email=f"burst-{uuid4()}@ordium.local", status=MerchantStatus.ACTIVE)
    db.add(merchant)
    db.flush()
    _, raw_key = ApiKeyService(db).create_key(merchant=merchant, name="burst", environment="live")
    db.commit()
    return merchant, {"Authorization": f"Bearer {raw_key}"}


def _payload(phone: str, **extra):
    body = {
        "external_order_id": f"burst-{uuid4()}",
        "first_name": "Karim", "last_name": "Benali",
        "phone": phone,
        "wilaya": "Algiers", "commune": "Bab Ezzouar", "address": "12 Rue des Freres",
        "total_amount": "5000.00", "currency": "DZD",
    }
    body.update(extra)
    return body


def _phone() -> str:
    return f"0661{uuid4().int % 10**6:06d}"


def _post(headers, **kw):
    response = client.post("/api/v1/orders", json=_payload(**kw), headers=headers)
    assert response.status_code == 201, response.text
    return response.json()


def _latest(db, order_id: str):
    db.expire_all()
    return RiskAssessmentRepository(db).get_latest_for_order(UUID(order_id))


def test_burst_raises_the_earlier_orders_too():
    db = SessionLocal()
    try:
        _, headers = _merchant_key(db)
        phone = _phone()
        created = [_post(headers, phone=phone, total_amount=f"{5000 + i}.00") for i in range(10)]

        first_response_events = {e["event_type"] for e in created[0]["risk"]["events"]}
        assert RiskEventType.HIGH_PHONE_VELOCITY.value not in first_response_events  # nothing had happened yet

        scores = []
        for body in created:
            assessment = _latest(db, body["order_id"])
            types = {e.event_type for e in assessment.events}
            assert RiskEventType.HIGH_PHONE_VELOCITY in types, body["external_order_id"]
            scores.append(assessment.score)
        # The first order of the burst no longer keeps its clean score.
        assert scores[0] > created[0]["risk"]["score"]

        first = _latest(db, created[0]["order_id"])
        history = first.feature_snapshot.features["reassessments"]
        assert history[0]["previous_score"] == created[0]["risk"]["score"]
        assert len(db.query(type(first)).filter_by(order_id=first.order_id).all()) == 1  # updated in place
        audit = db.query(AuditLog).filter(
            AuditLog.action == "order.risk_reassessed", AuditLog.resource_id == str(first.order_id),
        ).count()
        assert audit >= 1
    finally:
        db.close()


@pytest.mark.first_order_checks
def test_typed_input_signal_survives_reassessment():
    db = SessionLocal()
    try:
        _, headers = _merchant_key(db)
        phone = _phone()
        first = _post(headers, phone=phone, address="aaa")
        assert RiskEventType.LOW_QUALITY_IDENTITY.value in {e["event_type"] for e in first["risk"]["events"]}
        # SQLite stores whole seconds as text: an order in the same second
        # compares as "before" it. Postgres has no such artefact.
        db.get(Order, UUID(first["order_id"])).created_at = datetime.now(timezone.utc) - timedelta(minutes=1)
        db.commit()
        for i in range(4):
            _post(headers, phone=phone, total_amount=f"{6000 + i}.00")
        assessment = _latest(db, first["order_id"])
        types = [e.event_type for e in assessment.events]
        assert types.count(RiskEventType.LOW_QUALITY_IDENTITY) == 1
        assert RiskEventType.HIGH_PHONE_VELOCITY in types
    finally:
        db.close()


def test_unrelated_and_clean_orders_are_left_alone():
    db = SessionLocal()
    try:
        _, headers = _merchant_key(db)
        bystander = _post(headers, phone=_phone(), first_name="Amina", last_name="Saidi", address="4 Cite 20 Aout")
        repeat_phone = _phone()
        one = _post(headers, phone=repeat_phone)
        two = _post(headers, phone=repeat_phone, total_amount="7000.00")  # an honest second order
        assert two["risk"]["score"] == 0
        for body in (bystander, one):
            assessment = _latest(db, body["order_id"])
            assert assessment.score == body["risk"]["score"]
            assert "reassessments" not in assessment.feature_snapshot.features
    finally:
        db.close()


def test_closed_orders_are_not_reassessed():
    db = SessionLocal()
    try:
        _, headers = _merchant_key(db)
        phone = _phone()
        first = _post(headers, phone=phone)
        order = db.get(Order, UUID(first["order_id"]))
        order.status = OrderStatus.DELIVERED
        db.commit()
        for i in range(5):
            _post(headers, phone=phone, total_amount=f"{6000 + i}.00")
        assert _latest(db, first["order_id"]).score == first["risk"]["score"]
    finally:
        db.close()


def test_escalated_order_enters_the_decision_queue():
    db = SessionLocal()
    try:
        _, headers = _merchant_key(db)
        phone = _phone()
        # Different names on one phone, quickly: the later orders reach REVIEW.
        created = [
            _post(headers, phone=phone, first_name=name, last_name="Zerrouki", total_amount=f"{5000 + i}.00")
            for i, name in enumerate(["Yacine", "Nabil", "Sofiane", "Rachid", "Mourad", "Hakim"])
        ]
        assert created[0]["risk"]["decision"] == "allow"
        first = _latest(db, created[0]["order_id"])
        assert first.decision in (RiskDecision.REVIEW, RiskDecision.REJECT)
        shipment = db.query(Shipment).filter(Shipment.order_id == first.order_id).one()
        assert shipment.hold_reason in ("review", "rejected")
        assert shipment.next_attempt_at is None
    finally:
        db.close()


def test_windows_are_bounded_around_the_reassessed_order():
    """Orders far after the earlier one do not count in its short windows."""
    from app.models.customer import Customer
    from app.models.phone_identifier import PhoneIdentifier
    from app.services.risk_rules import RiskRules
    from app.repositories.order_repository import OrderRepository
    from app.services.risk_service import RiskService

    db = SessionLocal()
    try:
        merchant = Merchant(name="Win", email=f"win-{uuid4()}@ordium.local", status=MerchantStatus.ACTIVE)
        customer = Customer(first_name="W", last_name="U", normalized_name=f"w {uuid4().hex}")
        phone = PhoneIdentifier(phone=_phone())
        db.add_all([merchant, customer, phone])
        db.flush()
        now = datetime.now(timezone.utc)

        def order(at):
            o = Order(merchant_id=merchant.id, customer_id=customer.id, phone_identifier_id=phone.id,
                      external_order_id=f"W-{uuid4()}", status=OrderStatus.PENDING, total_amount=5000,
                      currency="DZD", first_name="W", last_name="U", created_at=at)
            db.add(o)
            db.flush()
            return o

        profile = RiskService(db)._get_or_create_profile(merchant.id)
        rules = RiskRules(OrderRepository(db), profile, look_ahead=True)

        early = order(now - timedelta(hours=6))
        burst = [order(now - timedelta(minutes=10 - i)) for i in range(4)]
        # Far before the burst: not part of it.
        assert rules.evaluate_phone_velocity(early).event is None
        # First and last order of the burst both see the three others.
        assert rules.evaluate_phone_velocity(burst[0]).event is not None
        assert rules.evaluate_phone_velocity(burst[-1]).event is not None
    finally:
        db.rollback()
        db.close()


def test_look_ahead_does_not_widen_the_window():
    """Orders spread 7 minutes apart never have 3 others within 15 minutes on
    one side; re-scoring the middle one must not add both sides together."""
    from app.models.customer import Customer
    from app.models.phone_identifier import PhoneIdentifier
    from app.services.risk_rules import RiskRules
    from app.repositories.order_repository import OrderRepository
    from app.services.risk_service import RiskService

    db = SessionLocal()
    try:
        merchant = Merchant(name="Spread", email=f"spread-{uuid4()}@ordium.local", status=MerchantStatus.ACTIVE)
        customer = Customer(first_name="S", last_name="U", normalized_name=f"s {uuid4().hex}")
        phone = PhoneIdentifier(phone=_phone())
        db.add_all([merchant, customer, phone])
        db.flush()
        start = datetime.now(timezone.utc) - timedelta(hours=1)
        orders = []
        for i in range(5):
            o = Order(merchant_id=merchant.id, customer_id=customer.id, phone_identifier_id=phone.id,
                      external_order_id=f"S-{uuid4()}", status=OrderStatus.PENDING, total_amount=5000,
                      currency="DZD", first_name="S", last_name="U", created_at=start + timedelta(minutes=7 * i))
            db.add(o)
            orders.append(o)
        db.flush()
        rules = RiskRules(OrderRepository(db), RiskService(db)._get_or_create_profile(merchant.id), look_ahead=True)
        assert all(rules.evaluate_phone_velocity(o).event is None for o in orders)
    finally:
        db.rollback()
        db.close()
