"""Idempotency keys are scoped per store."""
from uuid import uuid4

from fastapi.testclient import TestClient

from app.db.database import SessionLocal
from app.main import app
from app.models.store import Store
from app.services.api_key_service import ApiKeyService
from tests.test_api_boundaries import create_active_merchant, payload

client = TestClient(app)


def _two_store_keys():
    db = SessionLocal()
    try:
        merchant = create_active_merchant(db)
        stores = []
        for name in ("A", "B"):
            store = Store(merchant_id=merchant.id, name=f"Store {name}", slug=f"s{name.lower()}-{uuid4().hex[:10]}", is_active=True)
            db.add(store)
            db.flush()
            stores.append(store)
        keys = [
            ApiKeyService(db).create_key(merchant, f"key-{s.name}", "test", ["orders:write"], store_id=s.id)[1]
            for s in stores
        ]
        db.commit()
        return keys, [s.id for s in stores]
    finally:
        db.close()


def test_same_key_and_payload_in_two_stores_creates_two_orders():
    (key_a, key_b), (store_a, store_b) = _two_store_keys()
    body = payload(f"idem-{uuid4()}", "0555000777")
    idem = f"shared-{uuid4()}"
    first = client.post("/api/v1/orders", json=body, headers={"Authorization": f"Bearer {key_a}", "Idempotency-Key": idem})
    second = client.post("/api/v1/orders", json=body, headers={"Authorization": f"Bearer {key_b}", "Idempotency-Key": idem})
    assert first.status_code == 201, first.text
    assert second.status_code == 201, second.text
    assert first.json()["order_id"] != second.json()["order_id"]


def test_retry_within_one_store_replays_the_same_order():
    (key_a, _), _ = _two_store_keys()
    body = payload(f"idem-{uuid4()}", "0555000778")
    idem = f"retry-{uuid4()}"
    headers = {"Authorization": f"Bearer {key_a}", "Idempotency-Key": idem}
    first = client.post("/api/v1/orders", json=body, headers=headers)
    again = client.post("/api/v1/orders", json=body, headers=headers)
    assert first.status_code == 201, first.text
    assert again.status_code in (200, 201), again.text
    assert again.json()["order_id"] == first.json()["order_id"]
    changed = dict(body, total_amount="9999.00")
    conflict = client.post("/api/v1/orders", json=changed, headers=headers)
    assert conflict.status_code == 422  # existing contract for a reused key
