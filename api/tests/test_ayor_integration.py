import base64
import json

import pytest

from app.api.v1.integration_connections import SUPPORTED_PLATFORMS, URL_TOKEN_PLATFORMS, _url_token_matches
from app.api.v1.integrations import _normalize_order
from app.services import ayor_payload

# Order from the Ayor Webhooks V1 documentation sample.
AYOR_ORDER = {
    "order_id": "10e0e5ff-c844-4ad8-80f5-7024c5df8d39",
    "display_id": 33,
    "confirmation_status": "Pending",
    "delivery_status": None,
    "total_price": 1800,
    "delivery_price": 0,
    "currency": "DZD",
    "payment_method": "cod",
    "payment_status": "pending",
    "is_stop_desk": False,
    "shipping_id": None,
    "client_note": None,
    "client_info": {
        "full_name": "Mohamed Amine Saadi",
        "phone_number": "0550123456",
        "email": None,
        "state": "12 - Tébessa - تبسة",
        "city": "بئر العاتر",
    },
    "custom_fields": [
        {"field_id": "f1", "field_name": "text", "custom_title": "Custom Address", "value": "حي 200 مسكن", "item_id": None},
    ],
    "order_lines": [
        {"product_id": "p1", "product_name": "Montre", "variant_name": None, "quantity": 2,
         "unit_price": 1000, "reduced_price": 900, "total_price": 1800, "sku": None, "shipping_id": None},
    ],
    "bundle_lines": [],
    "shop_info": {"shop_id": "481", "shop_name": "Test shop", "shop_subdomain": "my-shop"},
}


def _envelope(event: dict, attributes: dict | None = None) -> dict:
    return {
        "deliveryAttempt": 1,
        "message": {
            "attributes": attributes or {},
            "data": base64.b64encode(json.dumps(event).encode()).decode(),
        },
        "subscription": "projects/x/subscriptions/webhook-2734-order.created-abc",
    }


def test_ayor_is_a_supported_url_token_platform():
    assert "ayor" in SUPPORTED_PLATFORMS
    assert "ayor" in URL_TOKEN_PLATFORMS


def test_unwrap_decodes_pubsub_envelope_and_fills_attributes():
    event = ayor_payload.unwrap_delivery(_envelope(
        {"event_id": "e1", "data": AYOR_ORDER},
        {"event_type": "order.created", "shop_id": "481"},
    ))
    assert ayor_payload.event_type(event) == "order.created"
    assert event["data"]["order_id"] == AYOR_ORDER["order_id"]
    assert ayor_payload.event_shop_refs(event) == {"481", "my-shop"}


def test_unwrap_accepts_already_decoded_event():
    event = ayor_payload.unwrap_delivery({"event_type": "order.created", "data": AYOR_ORDER})
    assert event["data"] is AYOR_ORDER


@pytest.mark.parametrize("body", [
    {"message": {"data": "not base64!!"}},
    {"message": {"data": base64.b64encode(b"[1,2]").decode()}},
    {"hello": "world"},
])
def test_unwrap_rejects_unreadable_bodies(body):
    with pytest.raises(ayor_payload.AyorPayloadError):
        ayor_payload.unwrap_delivery(body)


def test_ayor_order_normalizes_to_ordium_order():
    normalized = _normalize_order(ayor_payload.to_store_order(AYOR_ORDER), AYOR_ORDER["order_id"])
    assert normalized.external_order_id == AYOR_ORDER["order_id"]
    assert normalized.first_name == "Mohamed"
    assert normalized.last_name == "Amine Saadi"
    assert normalized.phone.endswith("550123456")
    assert "Tébessa" in normalized.wilaya or normalized.wilaya.startswith("12")
    assert normalized.commune == "بئر العاتر"
    assert normalized.address == "حي 200 مسكن"
    assert normalized.delivery_type == "home"
    assert str(normalized.total_amount) in {"1800", "1800.00"}
    assert len(normalized.items) == 1
    # The discounted price is what the shopper pays.
    assert normalized.items[0].unit_price == 900
    assert normalized.items[0].quantity == 2


def test_stop_desk_order_without_address_field_uses_commune():
    order = {**AYOR_ORDER, "is_stop_desk": True, "custom_fields": []}
    normalized = _normalize_order(ayor_payload.to_store_order(order), order["order_id"])
    assert normalized.delivery_type == "stop_desk"
    assert normalized.address == "بئر العاتر"


def test_variant_is_kept_in_item_name():
    line = {**AYOR_ORDER["order_lines"][0], "variant_name": "Noir", "reduced_price": None}
    mapped = ayor_payload.to_store_order({**AYOR_ORDER, "order_lines": [line]})
    assert mapped["line_items"][0]["name"] == "Montre - Noir"
    assert mapped["line_items"][0]["price"] == 1000


@pytest.mark.parametrize("raw,expected", [
    ("my-shop", "my-shop"),
    ("https://My-Shop.ayor.store/", "my-shop"),
    ("481", "481"),
])
def test_shop_reference_is_normalized(raw, expected):
    assert ayor_payload.normalize_shop_ref(raw) == expected


def test_url_token_is_compared_exactly():
    assert _url_token_matches("secret-token-value", ["secret-token-value"])
    assert not _url_token_matches("secret-token-valuX", ["secret-token-value"])
    assert not _url_token_matches(None, ["secret-token-value"])
    assert not _url_token_matches("", ["secret-token-value"])


def test_ayor_connection_receives_pubsub_order_end_to_end(monkeypatch):
    from uuid import uuid4

    from fastapi.testclient import TestClient

    from app.db.database import SessionLocal
    from app.main import app
    from app.models.enums import MerchantStatus
    from app.models.merchant import Merchant
    from app.models.store import Store
    from app.services.api_key_service import ApiKeyService

    client = TestClient(app)
    db = SessionLocal()
    try:
        merchant = Merchant(name="Ayor Merchant", email=f"ayor-{uuid4()}@ordium.local", status=MerchantStatus.ACTIVE)
        db.add(merchant)
        db.flush()
        store = Store(merchant_id=merchant.id, name="Ayor Shop", slug=f"ayor-{uuid4().hex[:12]}", is_active=True)
        db.add(store)
        db.flush()
        _, raw_key = ApiKeyService(db).create_key(
            merchant, "Ayor integration manager", environment="live", scopes=["keys:manage"], key_kind="system",
        )
        store_id = str(store.id)
        db.commit()
    finally:
        db.close()

    shop = f"shop-{uuid4().hex[:10]}"
    created = client.post(
        "/api/v1/integrations/connections",
        json={"store_id": store_id, "platform": "ayor", "external_store_id": f"https://{shop}.ayor.store/", "display_name": "Ayor"},
        headers={"Authorization": f"Bearer {raw_key}"},
    )
    assert created.status_code == 201, created.text
    connection = created.json()
    assert connection["external_store_id"] == shop
    base_url, token = connection["webhook_url"].rsplit("/", 1)
    assert token
    assert "?token=" not in connection["webhook_url"]

    # Listing never reveals the token.
    listed = client.get("/api/v1/integrations/connections", headers={"Authorization": f"Bearer {raw_key}"}).json()
    assert all("token=" not in item["webhook_url"] for item in listed)

    captured = {}

    def fake_ingest(order, merchant_id, received_store_id, event_id):
        captured.update(order=order, store_id=str(received_store_id), event_id=event_id)
        return {"accepted": True, "order_id": "ordium-test-order", "replayed": False}

    monkeypatch.setattr("app.api.v1.integrations._ingest", fake_ingest)
    order = {**AYOR_ORDER, "shop_info": {**AYOR_ORDER["shop_info"], "shop_subdomain": shop}}
    body = _envelope({"event_id": "e1", "event_type": "order.created", "data": order})

    assert client.post(base_url, json=body).status_code == 401
    assert client.post(f"{base_url}/wrong-token", json=body).status_code == 401
    assert client.post(f"{base_url}?token=wrong-token", json=body).status_code == 401
    # Legacy query-token URLs remain valid during the migration window.
    legacy = client.post(f"{base_url}?token={token}", json=body)
    assert legacy.status_code == 200, legacy.text

    accepted = client.post(connection["webhook_url"], json=body)
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["accepted"] is True
    assert captured["store_id"] == store_id
    assert captured["event_id"] == f"ayor:{connection['id']}:ayor:order:{AYOR_ORDER['order_id']}"
    assert captured["order"]["customer"]["phone"] == "0550123456"

    # order.updated is acknowledged without creating anything.
    captured.clear()
    updated = client.post(connection["webhook_url"], json=_envelope({"event_type": "order.updated", "data": order}))
    assert updated.status_code == 200
    assert updated.json().get("ignored") is True
    assert not captured

    # An order from another Ayor shop is not ingested.
    other = {**AYOR_ORDER, "order_id": str(uuid4()), "shop_info": {"shop_id": "999", "shop_subdomain": "someone-else"}}
    mismatch = client.post(connection["webhook_url"], json=_envelope({"event_type": "order.created", "data": other}))
    assert mismatch.status_code == 200
    assert not captured

    # Rotating the token returns a new path URL once and invalidates the previous token.
    rotated = client.post(
        f"/api/v1/integrations/connections/{connection['id']}/rotate-webhook-token",
        headers={"Authorization": f"Bearer {raw_key}"},
    )
    assert rotated.status_code == 200, rotated.text
    new_base, new_token = rotated.json()["webhook_url"].rsplit("/", 1)
    assert new_token and new_token != token
    assert client.post(connection["webhook_url"], json=body).status_code == 401
    assert client.post(rotated.json()["webhook_url"], json=body).status_code == 200


def test_store_order_records_its_source_and_always_notifies():
    from uuid import uuid4

    from app.db.database import SessionLocal
    from app.models.enums import MerchantStatus
    from app.models.merchant import Merchant
    from app.models.notification import Notification
    from app.models.store import Store
    from app.schemas.order import OrderCreate
    from app.services.order_service import OrderService

    db = SessionLocal()
    try:
        merchant = Merchant(name="Source Merchant", email=f"source-{uuid4()}@ordium.local", status=MerchantStatus.ACTIVE)
        db.add(merchant)
        db.flush()
        store = Store(merchant_id=merchant.id, name="Source Shop", slug=f"src-{uuid4().hex[:12]}", is_active=True)
        db.add(store)
        db.commit()
        result = OrderService(db).create_order(
            merchant_id=merchant.id,
            store_id=store.id,
            data=OrderCreate(
                external_order_id=f"ayor-{uuid4()}", first_name="Ali", last_name="Bena", phone="0555000123",
                wilaya="Alger", commune="Bab Ezzouar", address="1 Test Street", total_amount="3000.00", currency="DZD",
            ),
            idempotency_key=None,
            source="ayor",
        )
        assert result.order.source == "ayor"
        kinds = {
            row.notification_type
            for row in db.query(Notification).filter(Notification.resource_id == str(result.order.id)).all()
        }
        # Exactly one notification per order: "received" for accepted ones, a risk alert otherwise.
        assert len(kinds) == 1
        assert kinds <= {"order.received", "order.risk.review", "order.risk.reject"}
    finally:
        db.close()
