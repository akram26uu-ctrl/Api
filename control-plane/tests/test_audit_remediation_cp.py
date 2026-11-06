"""Login lockout scoping, uniform resend-verification, business-category sync, shared-config proxy key."""
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

import app.api.auth as auth_routes
from app.db import SessionLocal
from app.main import app
from app.models import EmailVerificationToken, Organization, User
from app.services.ordium_api import OrdiumApiError, OrdiumProvisioningClient
from tests.test_session_security import _user_with_session

client = TestClient(app)


# ------------------------------------------------------------- login lockout

def test_failures_from_one_ip_do_not_lock_the_owner_out_elsewhere(monkeypatch):
    _, _, email = _user_with_session(expires_in=timedelta(days=1), password="Correct-Password-123")
    monkeypatch.setattr(auth_routes, "_rate_limit", lambda *a, **k: None)
    current_ip = {"value": "198.51.100.7"}
    monkeypatch.setattr(auth_routes, "client_ip", lambda request: current_ip["value"])
    for _ in range(auth_routes._FAILED_LOGIN_LIMIT):
        assert client.post("/api/v1/auth/login", json={"email": email, "password": "Wrong-Password-1"}).status_code == 401
    attacker = client.post("/api/v1/auth/login", json={"email": email, "password": "Correct-Password-123"})
    assert attacker.status_code == 429
    current_ip["value"] = "203.0.113.9"
    assert auth_routes._account_locked(email, "203.0.113.9") is False
    auth_routes._clear_failed_logins(email)


def test_distributed_guessing_hits_the_account_ceiling(monkeypatch):
    email = f"ceiling-{uuid4().hex}@example.com"
    for i in range(auth_routes._FAILED_LOGIN_ACCOUNT_LIMIT):
        auth_routes._record_failed_login(email, f"10.0.{i // 250}.{i % 250}")
    assert auth_routes._account_locked(email, "192.0.2.200") is True
    auth_routes._clear_failed_logins(email)
    assert auth_routes._account_locked(email, "192.0.2.200") is False


# ------------------------------------------------------ resend verification

def _pending_user():
    db = SessionLocal()
    try:
        user = User(email=f"pending-{uuid4().hex}@example.com", password_hash="x", first_name="P", last_name="U",
                    status="pending")
        db.add(user)
        db.commit()
        return user.email
    finally:
        db.close()


def _verified_user():
    db = SessionLocal()
    try:
        user = User(email=f"verified-{uuid4().hex}@example.com", password_hash="x", first_name="V", last_name="U",
                    status="active", email_verified_at=datetime.now(timezone.utc))
        db.add(user)
        db.commit()
        return user.email
    finally:
        db.close()


@pytest.mark.parametrize("kind", ["missing", "verified", "pending"])
def test_resend_verification_response_is_identical_for_every_account_state(monkeypatch, kind):
    monkeypatch.setattr(auth_routes, "_rate_limit", lambda *a, **k: None)
    sent = []
    monkeypatch.setattr(auth_routes, "send_verification_email", lambda **kw: sent.append(kw))
    email = {"missing": lambda: f"nobody-{uuid4().hex}@example.com", "verified": _verified_user,
             "pending": _pending_user}[kind]()
    responses = [client.post("/api/v1/auth/resend-verification", json={"email": email}) for _ in range(3)]
    # The second and third calls hit the two-minute cooldown for pending accounts.
    assert [r.status_code for r in responses] == [200, 200, 200]
    assert len({r.text for r in responses}) == 1
    assert responses[0].json() == auth_routes._RESEND_RESPONSE
    assert len(sent) == (1 if kind == "pending" else 0)


def test_resend_email_failure_does_not_reveal_pending_state(monkeypatch):
    monkeypatch.setattr(auth_routes, "_rate_limit", lambda *a, **k: None)

    def boom(**kwargs):
        raise auth_routes.EmailDeliveryError("down")

    monkeypatch.setattr(auth_routes, "send_verification_email", boom)
    email = _pending_user()
    response = client.post("/api/v1/auth/resend-verification", json={"email": email})
    assert response.status_code == 200 and response.json() == auth_routes._RESEND_RESPONSE
    db = SessionLocal()
    try:
        user = db.scalar(select(User).where(User.email == email))
        assert db.scalar(select(EmailVerificationToken).where(EmailVerificationToken.user_id == user.id)) is None
    finally:
        db.close()


# --------------------------------------------------- business category sync

_ACCOUNT = {"first_name": "Sara", "last_name": "Test", "organization_name": "Org", "country": "Algeria"}


def test_business_type_change_is_pushed_to_risk_api(monkeypatch):
    raw, _, _ = _user_with_session(expires_in=timedelta(days=1))
    calls = []
    monkeypatch.setattr(OrdiumProvisioningClient, "update_business_category",
                        lambda self, merchant_id, business_type: calls.append((merchant_id, business_type)))
    response = client.patch("/api/v1/auth/account", json={**_ACCOUNT, "business_type": "fashion"},
                            cookies={"ordium_session": raw})
    assert response.status_code == 200, response.text
    assert len(calls) == 1 and calls[0][1] == "fashion"
    # Unchanged business type: no extra call.
    client.patch("/api/v1/auth/account", json={**_ACCOUNT, "business_type": "fashion"}, cookies={"ordium_session": raw})
    assert len(calls) == 1


def test_business_type_not_saved_when_risk_api_sync_fails(monkeypatch):
    raw, _, _ = _user_with_session(expires_in=timedelta(days=1))

    def fail(self, merchant_id, business_type):
        raise OrdiumApiError("down")

    monkeypatch.setattr(OrdiumProvisioningClient, "update_business_category", fail)
    response = client.patch("/api/v1/auth/account", json={**_ACCOUNT, "business_type": "electronics"},
                            cookies={"ordium_session": raw})
    assert response.status_code == 503
    me = client.get("/api/v1/auth/me", cookies={"ordium_session": raw})
    assert me.json()["organization"]["business_type"] != "electronics"


# ------------------------------------------------- shared-config proxy credential

@pytest.mark.parametrize(("path", "method", "requested", "expected"), [
    ("/risk-profile", "PATCH", "test", "live"),
    ("/shipping/settings", "PUT", "test", "live"),
    ("/confirmation-settings", "PUT", "test", "live"),
    ("/risk-profile", "GET", "test", "test"),
    ("/shipping/routes", "POST", "test", "test"),
    ("/orders", "POST", "test", "test"),
    ("/risk-profile", "PATCH", "live", "live"),
])
def test_shared_settings_writes_use_live_dashboard_credential(path, method, requested, expected):
    from app.api.dashboard_proxy import _credential_environment
    assert _credential_environment(path, method, requested) == expected
