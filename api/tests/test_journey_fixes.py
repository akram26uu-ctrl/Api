"""Fixes from the 2026-11-24 customer-journey review (sign-up -> orders -> shipping)."""
import hashlib
import hmac
import json
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.core.outcomes import is_bad_outcome
from app.db.database import SessionLocal
from app.main import app
from app.models.enums import MerchantStatus, OrderStatus
from app.models.merchant import Merchant
from app.models.order import Order
from app.models.order_outcome import OrderOutcome
from app.models.store import Store
from app.services.api_key_service import ApiKeyService

client = TestClient(app)


def _merchant(environment="test", scopes=None):
    db = SessionLocal()
    try:
        merchant = Merchant(name="Journey", email=f"journey-{uuid4()}@ordium.local", status=MerchantStatus.ACTIVE,
                            is_shadow_mode_enabled=False)
        db.add(merchant)
        db.flush()
        store = Store(merchant_id=merchant.id, name="Journey", slug=f"j-{uuid4().hex[:10]}", is_active=True)
        db.add(store)
        db.flush()
        _, key = ApiKeyService(db).create_key(merchant, "journey", environment=environment, scopes=scopes,
                                              key_kind="system")
        ids = (merchant.id, store.id)
        db.commit()
    finally:
        db.close()
    return ids[0], ids[1], {"Authorization": f"Bearer {key}"}


def _order(external_id, street, phone="0661234567", amount="4500"):
    return {
        "external_order_id": external_id, "first_name": "Yacine", "last_name": "Bouallem", "phone": phone,
        "wilaya": "Blida", "commune": "Boufarik", "address": street, "total_amount": amount, "currency": "DZD",
        "items": [{"product_name": "Sac", "sku": "BAG-1", "quantity": 1, "unit_price": amount}],
    }


def test_repeated_order_goes_to_review_even_with_a_retyped_street():
    _merchant_id, store_id, headers = _merchant()
    first = client.post(f"/api/v1/orders?store_id={store_id}", json=_order(f"D-{uuid4().hex[:6]}", "Cité 20 Août, Bt 5"),
                        headers={**headers, "Idempotency-Key": uuid4().hex})
    assert first.status_code == 201, first.text
    assert first.json()["risk"]["decision"] == "allow"
    again = client.post(f"/api/v1/orders?store_id={store_id}", json=_order(f"D-{uuid4().hex[:6]}", "cite 20 aout bat 5"),
                        headers={**headers, "Idempotency-Key": uuid4().hex})
    assert again.status_code == 201, again.text
    risk = again.json()["risk"]
    assert risk["decision"] == "review"
    assert "duplicate_order_pattern" in json.dumps(risk)


def test_same_phone_with_another_amount_is_not_a_duplicate():
    _merchant_id, store_id, headers = _merchant()
    for amount in ("4500", "9000"):
        r = client.post(f"/api/v1/orders?store_id={store_id}",
                        json=_order(f"N-{uuid4().hex[:6]}", "Cité 20 Août", phone="0770112233", amount=amount),
                        headers={**headers, "Idempotency-Key": uuid4().hex})
        assert r.status_code == 201, r.text
    assert "duplicate_order_pattern" not in json.dumps(r.json()["risk"])


def _custom_connection():
    merchant_id, store_id, headers = _merchant(environment="live", scopes=["keys:manage"])
    r = client.post("/api/v1/integrations/connections", headers=headers, json={
        "store_id": str(store_id), "platform": "custom",
        "external_store_id": f"shop-{uuid4().hex[:8]}.example.test", "display_name": "Journey shop",
    })
    assert r.status_code == 201, r.text
    return merchant_id, store_id, r.json()


def _send(connection, payload):
    body = json.dumps(payload).encode()
    signature = hmac.new(connection["webhook_secret"].encode(), body, hashlib.sha256).hexdigest()
    return client.post(f"/api/v1/integrations/webhooks/custom/{connection['id']}", content=body,
                       headers={"Content-Type": "application/json", "X-ORDIUM-Signature": signature})


def _store_order(order_id, city="Boufarik"):
    address = {"wilaya": "Blida", "address": "Cité 20 Août"}
    if city:
        address["commune"] = city
    return {"id": order_id, "customer": {"first_name": "Amine", "last_name": "K", "phone": "0550998877"},
            "shipping_address": address, "total_price": "4200", "currency": "DZD",
            "items": [{"name": "Chaussures", "sku": "SH-1", "quantity": 1, "unit_price": "4200"}]}


def test_order_cancelled_in_the_store_is_closed_without_blaming_the_buyer():
    merchant_id, _store_id, connection = _custom_connection()
    order_id = f"C-{uuid4().hex[:6]}"
    created = _send(connection, {"event": "order.created", "event_id": uuid4().hex, "data": _store_order(order_id)})
    assert created.status_code == 200 and created.json().get("order_id"), created.text
    cancelled = _send(connection, {"event": "order.cancelled", "event_id": uuid4().hex, "data": {"id": order_id}})
    assert cancelled.status_code == 200 and cancelled.json()["cancelled"] is True, cancelled.text
    with SessionLocal() as db:
        order = db.query(Order).filter(Order.merchant_id == merchant_id, Order.external_order_id == order_id).one()
        outcome = db.query(OrderOutcome).filter(OrderOutcome.order_id == order.id).one()
        assert order.status == OrderStatus.CANCELLED
        assert (outcome.source, outcome.reason) == ("store", "store_cancelled")
        assert not is_bad_outcome(outcome.outcome_status, outcome.reason)
    # A repeated delivery of the same cancellation changes nothing.
    again = _send(connection, {"event": "order.cancelled", "event_id": uuid4().hex, "data": {"id": order_id}})
    assert again.status_code == 200 and again.json().get("ignored") is True


def test_woocommerce_style_update_with_cancelled_status_cancels():
    from app.api.v1.integration_connections import _is_store_cancellation
    assert _is_store_cancellation("woocommerce", "order.updated", {"id": 5, "status": "cancelled"})
    assert not _is_store_cancellation("woocommerce", "order.updated", {"id": 5, "status": "processing"})
    assert _is_store_cancellation("shopify", "orders/cancelled", {"id": 5})


def test_store_order_without_commune_is_received_with_the_chief_town():
    merchant_id, _store_id, connection = _custom_connection()
    order_id = f"W-{uuid4().hex[:6]}"
    r = _send(connection, {"event": "order.created", "event_id": uuid4().hex, "data": _store_order(order_id, city=None)})
    assert r.status_code == 200 and r.json().get("order_id"), r.text
    with SessionLocal() as db:
        order = db.query(Order).filter(Order.merchant_id == merchant_id, Order.external_order_id == order_id).one()
        assert order.address_identifier is not None and order.address_identifier.commune


def test_carrier_return_without_delivery_attempt_does_not_count_against_the_buyer():
    assert not is_bad_outcome("returned", "carrier_return")
    assert is_bad_outcome("returned", "customer_refused")


@pytest.mark.plan_limits
def test_free_plan_ships_in_test_only():
    from app.services.entitlements import shipping_allowed
    free = Merchant(name="Free", email="free@ordium.local", plan_code="free")
    assert shipping_allowed(free, "test") is True
    assert shipping_allowed(free, "live") is False


def test_demo_carrier_is_not_offered_to_merchants(monkeypatch):
    from app.core.config import settings
    from app.services.carriers.registry import available_carriers
    codes = {c["code"] for c in available_carriers("live")}
    assert "ecotrack_demo" not in codes and "nitro_express" in codes
    monkeypatch.setattr(settings, "show_unlisted_carriers", True)
    assert "ecotrack_demo" in {c["code"] for c in available_carriers("live")}


def test_usage_reports_days_left_and_waiting_orders():
    _merchant_id, _store_id, headers = _merchant(environment="live", scopes=["metrics:read"])
    body = client.get("/api/v1/usage", headers=headers).json()
    assert 0 <= body["billing_cycle_resets_in_days"] <= 31
    assert body["orders_waiting_for_quota"] == 0
