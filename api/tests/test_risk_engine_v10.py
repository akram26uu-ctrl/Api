"""rules-v10: remote delivery zone, unanswered confirmations, cross-merchant
phone trust, and re-scoring of open orders when a linked order turns out bad."""
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient

from app.core.algeria_geo import remote_wilaya
from app.db.database import SessionLocal
from app.main import app
from app.models.address_identifier import AddressIdentifier
from app.models.customer import Customer
from app.models.enums import MerchantStatus, OrderStatus, RiskEventType
from app.models.merchant import Merchant
from app.models.order import Order
from app.models.order_confirmation_attempt import OrderConfirmationAttempt
from app.models.order_outcome import OrderOutcome
from app.models.phone_identifier import PhoneIdentifier
from app.repositories.risk_assessment_repository import RiskAssessmentRepository
from app.services.api_key_service import ApiKeyService
from app.services.risk_service import RiskService

client = TestClient(app)


def _merchant(db, age_days=60):
    m = Merchant(name="V10", email=f"v10-{uuid4()}@ordium.local", status=MerchantStatus.ACTIVE,
                 created_at=datetime.now(timezone.utc) - timedelta(days=age_days))
    db.add(m)
    db.flush()
    return m


def _customer(db, label="c"):
    c = Customer(first_name=label, last_name="User", normalized_name=f"{label} {uuid4().hex}")
    db.add(c)
    db.flush()
    return c


def _phone(db):
    p = PhoneIdentifier(phone=f"0662{uuid4().int % 10**6:06d}")
    db.add(p)
    db.flush()
    return p


def _address(db, wilaya, commune="Centre"):
    a = AddressIdentifier(normalized_address=f"rue {uuid4().hex}", wilaya=wilaya, commune=commune,
                          address_hash=uuid4().hex + uuid4().hex)
    db.add(a)
    db.flush()
    return a


def _order(db, merchant, customer=None, **kw):
    base = dict(
        merchant_id=merchant.id, customer_id=customer.id if customer else None,
        external_order_id=f"V10-{uuid4()}", status=OrderStatus.PENDING, total_amount=5000,
        currency="DZD", first_name="V", last_name="Ten", environment="live", data_origin="real",
        created_at=datetime.now(timezone.utc) - timedelta(days=3),
    )
    base.update(kw)
    order = Order(**base)
    db.add(order)
    db.flush()
    return order


def _types(db, order):
    return {e.event_type: e for e in RiskService(db).assess_order(order).events}


def test_remote_wilaya_names_and_codes():
    assert remote_wilaya("Tamanrasset") == "11"
    assert remote_wilaya("تمنراست") == "11"
    assert remote_wilaya("Djanet") == "56"
    assert remote_wilaya("56") == "56"
    assert remote_wilaya("Alger") is None
    assert remote_wilaya("Oran") is None
    assert remote_wilaya(None) is None


def test_remote_delivery_zone_signal():
    db = SessionLocal()
    try:
        m = _merchant(db)
        now = datetime.now(timezone.utc)
        far = _order(db, m, _customer(db), phone_identifier_id=_phone(db).id,
                     address_identifier_id=_address(db, "Tamanrasset").id, created_at=now)
        event = _types(db, far)[RiskEventType.REMOTE_DELIVERY_ZONE]
        assert event.score_impact == 10 and event.event_data["wilaya_code"] == "11"

        near = _order(db, m, _customer(db), phone_identifier_id=_phone(db).id,
                      address_identifier_id=_address(db, "Alger").id, created_at=now)
        assert RiskEventType.REMOTE_DELIVERY_ZONE not in _types(db, near)

        # Merchant turned it off.
        RiskService(db)._get_or_create_profile(m.id).remote_wilaya_score = 0
        db.flush()
        again = _order(db, m, _customer(db), phone_identifier_id=_phone(db).id,
                       address_identifier_id=_address(db, "Djanet").id, created_at=now)
        assert RiskEventType.REMOTE_DELIVERY_ZONE not in _types(db, again)
    finally:
        db.rollback()
        db.close()


def test_proven_buyer_in_the_far_south_is_not_penalised():
    db = SessionLocal()
    try:
        m, phone, buyer = _merchant(db), _phone(db), _customer(db, "south")
        address = _address(db, "Illizi")
        for _ in range(3):
            _order(db, m, buyer, phone_identifier_id=phone.id, address_identifier_id=address.id,
                   status=OrderStatus.DELIVERED)
        current = _order(db, m, buyer, phone_identifier_id=phone.id, address_identifier_id=address.id,
                         created_at=datetime.now(timezone.utc))
        types = _types(db, current)
        assert RiskEventType.TRUSTED_CUSTOMER_HISTORY in types
        assert RiskEventType.REMOTE_DELIVERY_ZONE not in types
    finally:
        db.rollback()
        db.close()


def _confirmation_case(db, no_answer: int, confirmed: int):
    m, phone, customer = _merchant(db), _phone(db), _customer(db, "conf")
    for outcome, count in (("no_answer", no_answer), ("confirmed", confirmed)):
        for _ in range(count):
            o = _order(db, m, customer, phone_identifier_id=phone.id)
            db.add(OrderConfirmationAttempt(order_id=o.id, merchant_id=m.id, environment="live",
                                            channel="whatsapp", outcome=outcome))
    db.flush()
    current = _order(db, m, customer, phone_identifier_id=phone.id, created_at=datetime.now(timezone.utc))
    return _types(db, current)


def test_unanswered_confirmations_signal():
    db = SessionLocal()
    try:
        fired = _confirmation_case(db, no_answer=3, confirmed=0)
        assert fired[RiskEventType.UNANSWERED_CONFIRMATIONS].event_data["unanswered_orders"] == 3
        assert RiskEventType.UNANSWERED_CONFIRMATIONS not in _confirmation_case(db, no_answer=1, confirmed=0)
        # Answers at least as often as not: an ordinary busy person.
        assert RiskEventType.UNANSWERED_CONFIRMATIONS not in _confirmation_case(db, no_answer=2, confirmed=2)
    finally:
        db.rollback()
        db.close()


def test_no_answer_followed_by_delivery_counts_as_answered():
    db = SessionLocal()
    try:
        m, phone, customer = _merchant(db), _phone(db), _customer(db, "late")
        for _ in range(3):
            o = _order(db, m, customer, phone_identifier_id=phone.id, status=OrderStatus.SHIPPED)
            db.add(OrderConfirmationAttempt(order_id=o.id, merchant_id=m.id, environment="live",
                                            channel="whatsapp", outcome="no_answer"))
        db.flush()
        current = _order(db, m, customer, phone_identifier_id=phone.id, created_at=datetime.now(timezone.utc))
        assert RiskEventType.UNANSWERED_CONFIRMATIONS not in _types(db, current)
    finally:
        db.rollback()
        db.close()


def _global_trust_case(db, *, delivered: int, bad: int = 0, merchant_count: int = 2, age_days: int = 60):
    merchants = [_merchant(db, age_days) for _ in range(merchant_count)]
    phone = _phone(db)
    plan = [("delivered", OrderStatus.DELIVERED)] * delivered + [("returned", OrderStatus.RETURNED)] * bad
    for i, (status, order_status) in enumerate(plan):
        o = _order(db, merchants[i % merchant_count], _customer(db, f"g{i}"), phone_identifier_id=phone.id,
                   status=order_status)
        db.add(OrderOutcome(order_id=o.id, outcome_status=status))
    db.flush()
    newcomer = _merchant(db)
    current = _order(db, newcomer, _customer(db, "first"), phone_identifier_id=phone.id,
                     created_at=datetime.now(timezone.utc))
    return _types(db, current)


def test_cross_merchant_phone_trust():
    db = SessionLocal()
    try:
        trusted = _global_trust_case(db, delivered=6)
        assert trusted[RiskEventType.GLOBAL_PHONE_TRUST].score_impact == -10
        # Too little history, a single merchant, a bad record, or throw-away merchants: no trust.
        assert RiskEventType.GLOBAL_PHONE_TRUST not in _global_trust_case(db, delivered=3)
        assert RiskEventType.GLOBAL_PHONE_TRUST not in _global_trust_case(db, delivered=6, merchant_count=1)
        assert RiskEventType.GLOBAL_PHONE_TRUST not in _global_trust_case(db, delivered=6, bad=2)
        assert RiskEventType.GLOBAL_PHONE_TRUST not in _global_trust_case(db, delivered=6, age_days=2)
    finally:
        db.rollback()
        db.close()


def test_local_trust_replaces_cross_merchant_trust():
    db = SessionLocal()
    try:
        merchants = [_merchant(db) for _ in range(2)]
        phone, buyer = _phone(db), _customer(db, "both")
        for i in range(6):
            o = _order(db, merchants[i % 2], buyer, phone_identifier_id=phone.id, status=OrderStatus.DELIVERED)
            db.add(OrderOutcome(order_id=o.id, outcome_status="delivered"))
        db.flush()
        current = _order(db, merchants[0], buyer, phone_identifier_id=phone.id, created_at=datetime.now(timezone.utc))
        result = RiskService(db).assess_order(current)
        impacts = [e.score_impact for e in result.events if e.score_impact < 0]
        assert impacts == [-10]  # one trust discount, not two stacked
        assert {e.event_type for e in result.events} >= {RiskEventType.TRUSTED_CUSTOMER_HISTORY}
    finally:
        db.rollback()
        db.close()


def _key(db):
    merchant = Merchant(name="Outcome", email=f"oc-{uuid4()}@ordium.local", status=MerchantStatus.ACTIVE)
    db.add(merchant)
    db.flush()
    _, raw = ApiKeyService(db).create_key(
        merchant=merchant, name="oc", environment="live",
        scopes=["orders:write", "orders:read", "outcomes:write"],
    )
    db.commit()
    return merchant, {"Authorization": f"Bearer {raw}"}


def _post_order(headers, phone, **extra):
    body = {
        "external_order_id": f"oc-{uuid4()}", "first_name": "Samir", "last_name": "Haddad", "phone": phone,
        "wilaya": "Algiers", "commune": "Bab Ezzouar", "address": "8 Rue Didouche",
        "total_amount": "5000.00", "currency": "DZD",
    }
    body.update(extra)
    response = client.post("/api/v1/orders", json=body, headers=headers)
    assert response.status_code == 201, response.text
    return response.json()


def test_refused_order_rescores_the_open_orders_on_the_same_phone():
    db = SessionLocal()
    try:
        merchant, headers = _key(db)
        phone = f"0663{uuid4().int % 10**6:06d}"
        # Spread over days so no burst signal is involved.
        created = []
        for i in range(6):
            body = _post_order(headers, phone, total_amount=f"{5000 + i * 100}.00")
            order = db.get(Order, UUID(body["order_id"]))
            order.created_at = datetime.now(timezone.utc) - timedelta(days=6 - i, hours=1)
            db.commit()
            created.append(body)
        open_order = created[-1]
        before = RiskAssessmentRepository(db).get_latest_for_order(UUID(open_order["order_id"]))
        assert RiskEventType.HIGH_CANCEL_RATE not in {e.event_type for e in before.events}
        before_score = before.score

        for body in created[:5]:
            response = client.post(
                f"/api/v1/orders/{body['order_id']}/outcome", headers=headers,
                json={"outcome_status": "returned", "source": "merchant", "reason": "customer_refused"},
            )
            assert response.status_code == 201, response.text

        db.expire_all()
        after = RiskAssessmentRepository(db).get_latest_for_order(UUID(open_order["order_id"]))
        assert RiskEventType.HIGH_CANCEL_RATE in {e.event_type for e in after.events}
        assert after.score > before_score
        history = after.feature_snapshot.features["reassessments"]
        assert history[-1]["trigger"] == "outcome"
        assert after.feature_snapshot.features["original_assessment"]["score"] == before_score
    finally:
        db.close()


def test_delivered_outcome_does_not_rescore_anything():
    db = SessionLocal()
    try:
        _, headers = _key(db)
        phone = f"0663{uuid4().int % 10**6:06d}"
        first = _post_order(headers, phone)
        db.get(Order, UUID(first["order_id"])).created_at = datetime.now(timezone.utc) - timedelta(days=2)
        db.commit()
        second = _post_order(headers, phone, total_amount="6100.00")
        response = client.post(
            f"/api/v1/orders/{first['order_id']}/outcome", headers=headers,
            json={"outcome_status": "delivered", "source": "merchant"},
        )
        assert response.status_code == 201, response.text
        db.expire_all()
        after = RiskAssessmentRepository(db).get_latest_for_order(UUID(second["order_id"]))
        assert "reassessments" not in after.feature_snapshot.features
    finally:
        db.close()
