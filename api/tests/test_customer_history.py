"""Exact previous-orders-by-phone history on GET /orders/{id}."""
from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy import event

from app.db.database import SessionLocal, engine
from app.main import app
from app.models.address_identifier import AddressIdentifier
from app.models.enums import MerchantStatus, OrderStatus, RiskDecision
from app.models.risk_assessment import RiskAssessment
from app.models.merchant import Merchant
from app.models.order import Order
from app.models.order_outcome import OrderOutcome
from app.models.phone_identifier import PhoneIdentifier
from app.models.store import Store
from app.services.api_key_service import ApiKeyService
from app.services.customer_history import customer_history

client = TestClient(app)


def _merchant(db, environment="live"):
    merchant = Merchant(name="H", email=f"h-{uuid4()}@ordium.local", status=MerchantStatus.ACTIVE,
                        is_shadow_mode_enabled=False)
    db.add(merchant)
    db.flush()
    _key, raw = ApiKeyService(db).create_key(merchant, "h", environment, ["orders:read"])
    db.commit()
    return merchant, {"Authorization": f"Bearer {raw}"}


def _phone(db):
    phone = PhoneIdentifier(phone=f"0555{uuid4().int % 10**6:06d}")
    db.add(phone)
    db.flush()
    return phone


def _order(db, merchant, phone, *, status=OrderStatus.PENDING, outcome=None, environment="live"):
    store_id = db.query(Store.id).filter(Store.merchant_id == merchant.id).limit(1).scalar()
    address = AddressIdentifier(normalized_address="1 a", wilaya="Oran", commune="Oran", address_hash=uuid4().hex * 2)
    db.add(address)
    db.flush()
    order = Order(merchant_id=merchant.id, store_id=store_id, phone_identifier_id=phone.id if phone else None,
                  address_identifier_id=address.id, external_order_id=f"H-{uuid4().hex[:8]}", status=status,
                  total_amount=4000, currency="DZD", first_name="A", last_name="B", environment=environment,
                  data_origin="real")
    db.add(order)
    db.flush()
    if outcome:
        db.add(OrderOutcome(order_id=order.id, outcome_status=outcome))
        db.flush()
    return order


def _fetch(order, headers):
    with SessionLocal() as db:
        db.add(RiskAssessment(order_id=order.id, score=30, decision=RiskDecision.ALLOW,
                              model_version="t", rules_version="t"))
        db.commit()
    response = client.get(f"/api/v1/orders/{order.id}", headers=headers)
    assert response.status_code == 200, response.text
    return response.json()["customer_history"]


def test_history_counts_by_phone_excluding_current():
    with SessionLocal() as db:
        merchant, headers = _merchant(db)
        phone = _phone(db)
        current = _order(db, merchant, phone)
        _order(db, merchant, phone, status=OrderStatus.DELIVERED)
        _order(db, merchant, phone, status=OrderStatus.RETURNED)
        _order(db, merchant, phone, status=OrderStatus.CANCELLED)
        _order(db, merchant, phone, status=OrderStatus.CONFIRMED)
        _order(db, merchant, phone, status=OrderStatus.SHIPPED)
        _order(db, merchant, _phone(db))  # other phone
        db.commit()
        history = _fetch(current, headers)
    assert history == {"scope": "phone", "previous_orders": 5, "delivered": 1, "returned": 1,
                       "cancelled": 1, "open": 2}


def test_history_isolated_by_merchant_and_environment():
    with SessionLocal() as db:
        merchant, headers = _merchant(db)
        other, _ = _merchant(db)
        phone = _phone(db)
        current = _order(db, merchant, phone)
        _order(db, other, phone, status=OrderStatus.DELIVERED)
        _order(db, merchant, phone, status=OrderStatus.DELIVERED, environment="test")
        mine = _order(db, merchant, phone, status=OrderStatus.DELIVERED)
        db.commit()
        history = _fetch(current, headers)
        assert history["previous_orders"] == 1 and history["delivered"] == 1
        assert mine.id != current.id


def test_history_uses_final_state_once():
    with SessionLocal() as db:
        merchant, headers = _merchant(db)
        phone = _phone(db)
        current = _order(db, merchant, phone)
        # Outcome wins over a stale status; shipped + outcome is no longer open.
        _order(db, merchant, phone, status=OrderStatus.SHIPPED, outcome="delivered")
        _order(db, merchant, phone, status=OrderStatus.DELIVERED, outcome="returned")
        _order(db, merchant, phone, status=OrderStatus.CONFIRMED, outcome="cancelled")
        db.commit()
        history = _fetch(current, headers)
    assert history == {"scope": "phone", "previous_orders": 3, "delivered": 1, "returned": 1,
                       "cancelled": 1, "open": 0}
    assert history["delivered"] + history["returned"] + history["cancelled"] + history["open"] == history["previous_orders"]


def test_history_null_without_phone():
    with SessionLocal() as db:
        merchant, headers = _merchant(db)
        current = _order(db, merchant, None)
        db.commit()
        assert _fetch(current, headers) is None


def test_history_is_a_single_query():
    with SessionLocal() as db:
        merchant, _ = _merchant(db)
        phone = _phone(db)
        current = _order(db, merchant, phone)
        for status in (OrderStatus.DELIVERED, OrderStatus.CANCELLED, OrderStatus.PENDING):
            _order(db, merchant, phone, status=status)
        db.commit()
        statements = []

        def count(conn, cursor, statement, *args):
            statements.append(statement)

        event.listen(engine, "before_cursor_execute", count)
        try:
            history = customer_history(db, current)
        finally:
            event.remove(engine, "before_cursor_execute", count)
        assert history.previous_orders == 3
        assert len(statements) == 1
