"""Security review 2026-11-29: API keys never bind to another merchant's store, and
dashboard session (system) keys cannot be rotated through the public API."""
from uuid import uuid4

from fastapi.testclient import TestClient

from app.db.database import SessionLocal
from app.main import app
from app.models.store import Store
from app.services.api_key_service import ApiKeyService
from tests.test_api_boundaries import create_active_merchant

client = TestClient(app)
SCOPES = ["keys:manage", "orders:write", "webhooks:manage"]


def _merchant_with_store(db):
    merchant = create_active_merchant(db)
    store = Store(merchant_id=merchant.id, name="S", slug=f"s-{uuid4().hex[:8]}", is_active=True)
    db.add(store); db.flush()
    return merchant, store


def test_key_and_webhook_refuse_a_foreign_store():
    db = SessionLocal()
    try:
        merchant_a, _ = _merchant_with_store(db)
        _, store_b = _merchant_with_store(db)
        _, raw = ApiKeyService(db).create_key(merchant_a, "admin", "live", SCOPES, key_kind="system")
        db.commit()
        headers = {"Authorization": f"Bearer {raw}"}
        r = client.post("/api/v1/api-keys", headers=headers,
                        json={"name": "x", "environment": "live", "scopes": ["orders:write"], "store_id": str(store_b.id)})
        assert r.status_code == 404, r.text
        r = client.post("/api/v1/webhooks", headers=headers,
                        json={"url": "https://example.com/hook", "events": ["order.created"], "store_id": str(store_b.id)})
        assert r.status_code in (404, 422), r.text
    finally:
        db.close()


def test_system_key_cannot_be_rotated():
    db = SessionLocal()
    try:
        merchant, store = _merchant_with_store(db)
        _, raw = ApiKeyService(db).create_key(merchant, "admin", "live", SCOPES, key_kind="system")
        session_key, _ = ApiKeyService(db).create_key(merchant, "Dashboard session (live)", "live", SCOPES, key_kind="system")
        db.commit()
        r = client.post(f"/api/v1/api-keys/{session_key.id}/rotate", headers={"Authorization": f"Bearer {raw}"})
        assert r.status_code == 404, r.text
    finally:
        db.close()
