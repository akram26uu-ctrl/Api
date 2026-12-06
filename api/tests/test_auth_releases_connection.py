"""Authentication must not keep a database connection checked out.

The rate limiter opens its own session right after authentication. If the
request session still held its connection, every request needed two pooled
connections at once and a handful of parallel dashboard requests exhausted the
pool (QueuePool timeout -> HTTP 500 in production).
"""
from uuid import uuid4

from fastapi.security import HTTPAuthorizationCredentials

from app.api.dependencies import get_current_api_key
from app.db.database import SessionLocal
from app.models.enums import MerchantStatus
from app.models.merchant import Merchant
from app.services.api_key_service import ApiKeyService


def _raw_key() -> str:
    with SessionLocal() as db:
        merchant = Merchant(name="Pool", email=f"pool-{uuid4()}@ordium.local", status=MerchantStatus.ACTIVE)
        db.add(merchant)
        db.flush()
        _, raw = ApiKeyService(db).create_key(merchant=merchant, name="live", environment="live", scopes=["orders:read"])
        db.commit()
        return raw


def test_authentication_ends_its_transaction_and_keeps_the_key_usable():
    raw = _raw_key()
    with SessionLocal() as db:
        api_key = get_current_api_key(HTTPAuthorizationCredentials(scheme="Bearer", credentials=raw), db)
        assert not db.in_transaction(), "request session still holds a pooled connection after authentication"
        # Attributes the rate limiter and endpoints read stay loaded.
        assert api_key.environment == "live"
        assert api_key.merchant is not None
        assert "orders:read" in api_key.scopes


def test_last_used_is_persisted_even_for_read_only_requests():
    raw = _raw_key()
    with SessionLocal() as db:
        key_id = get_current_api_key(HTTPAuthorizationCredentials(scheme="Bearer", credentials=raw), db).id
    with SessionLocal() as db:
        from app.models.api_key import ApiKey
        assert db.get(ApiKey, key_id).last_used_at is not None
