"""Forgot password -> emailed link -> new password; generic replies, single-use links, sessions revoked."""
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.core.config import settings
from app.db import SessionLocal
from app.main import app
from app.models.password_reset import PasswordResetToken
from app.services.ordium_api import OrdiumProvisioningClient

PASSWORD = "StrongPassword123"
NEW_PASSWORD = "BrandNewPass456"


@pytest.fixture(autouse=True)
def _setup(monkeypatch):
    from app.api import auth as auth_module
    auth_module._RATE_BUCKETS.clear()
    monkeypatch.setattr(settings, "require_email_verification", False)
    monkeypatch.setattr(OrdiumProvisioningClient, "provision_merchant", lambda self, **kw: uuid4())
    monkeypatch.setattr(OrdiumProvisioningClient, "activate_merchant", lambda self, merchant_id: None)
    monkeypatch.setattr(OrdiumProvisioningClient, "ensure_store", lambda self, merchant_id: (uuid4(), "Store"))
    monkeypatch.setattr(OrdiumProvisioningClient, "create_dashboard_key",
                        lambda self, merchant_id, environment="test": (uuid4(), f"ordium_{environment}_dash"))
    monkeypatch.setattr(OrdiumProvisioningClient, "revoke_api_key", lambda self, merchant_id, api_key_id: None)


@pytest.fixture
def mails(monkeypatch):
    sent = []
    monkeypatch.setattr("app.api.auth.send_password_reset_email", lambda **kw: sent.append(kw))
    return sent


def _account():
    client = TestClient(app)
    email = f"reset-{uuid4().hex[:8]}@example.com"
    r = client.post("/api/v1/auth/register", json={"email": email, "password": PASSWORD, "first_name": "Rania",
                                                   "last_name": "B", "organization_name": "Shop"})
    assert r.status_code == 201, r.text
    return client, email


def test_reset_flow_changes_password_and_signs_out_everywhere(mails):
    client, email = _account()
    assert client.get("/api/v1/auth/me").status_code == 200
    anon = TestClient(app)
    r = anon.post("/api/v1/auth/forgot-password", json={"email": email.upper()})
    assert r.status_code == 200 and len(mails) == 1 and mails[0]["recipient"] == email
    token = mails[0]["token"]

    assert anon.post("/api/v1/auth/reset-password", json={"token": token, "new_password": "weak"}).status_code == 422
    assert anon.post("/api/v1/auth/reset-password", json={"token": token, "new_password": NEW_PASSWORD}).status_code == 204
    assert client.get("/api/v1/auth/me").status_code == 401  # old session revoked
    # Single use.
    assert anon.post("/api/v1/auth/reset-password", json={"token": token, "new_password": NEW_PASSWORD}).status_code == 400
    assert anon.post("/api/v1/auth/login", json={"email": email, "password": PASSWORD}).status_code == 401
    assert anon.post("/api/v1/auth/login", json={"email": email, "password": NEW_PASSWORD}).status_code == 200


def test_unknown_email_gets_same_reply_and_no_mail(mails):
    anon = TestClient(app)
    r = anon.post("/api/v1/auth/forgot-password", json={"email": "nobody-%s@example.com" % uuid4().hex[:6]})
    _, email = _account()
    known = anon.post("/api/v1/auth/forgot-password", json={"email": email})
    assert r.status_code == known.status_code == 200 and r.json() == known.json()
    assert len(mails) == 1


def test_cooldown_and_only_newest_link_works(mails):
    _, email = _account()
    anon = TestClient(app)
    anon.post("/api/v1/auth/forgot-password", json={"email": email})
    anon.post("/api/v1/auth/forgot-password", json={"email": email})
    assert len(mails) == 1  # second request inside the 2-minute cooldown sends nothing
    first = mails[0]["token"]
    with SessionLocal() as db:  # move the first token back in time to pass the cooldown
        for row in db.query(PasswordResetToken).all():
            row.created_at = row.created_at - timedelta(minutes=5)
        db.commit()
    anon.post("/api/v1/auth/forgot-password", json={"email": email})
    assert len(mails) == 2
    assert anon.post("/api/v1/auth/reset-password", json={"token": first, "new_password": NEW_PASSWORD}).status_code == 400
    assert anon.post("/api/v1/auth/reset-password", json={"token": mails[1]["token"], "new_password": NEW_PASSWORD}).status_code == 204


def test_expired_link_is_refused(mails):
    _, email = _account()
    anon = TestClient(app)
    anon.post("/api/v1/auth/forgot-password", json={"email": email})
    with SessionLocal() as db:
        for row in db.query(PasswordResetToken).all():
            row.expires_at = datetime.now(timezone.utc) - timedelta(minutes=1)
        db.commit()
    assert anon.post("/api/v1/auth/reset-password", json={"token": mails[0]["token"], "new_password": NEW_PASSWORD}).status_code == 400


def test_change_and_reset_send_security_notice(monkeypatch, mails):
    notices = []
    monkeypatch.setattr("app.api.auth.send_password_changed_email", lambda **kw: notices.append(kw))
    client, email = _account()
    r = client.post("/api/v1/auth/change-password", json={"current_password": PASSWORD, "new_password": NEW_PASSWORD})
    assert r.status_code == 204 and notices[-1]["recipient"] == email
    assert client.post("/api/v1/auth/change-password",
                       json={"current_password": "Wrong-Password-1", "new_password": "Another-Pass-789"}).status_code == 400
    assert len(notices) == 1  # a refused change sends nothing
    anon = TestClient(app)
    anon.post("/api/v1/auth/forgot-password", json={"email": email})
    anon.post("/api/v1/auth/reset-password", json={"token": mails[-1]["token"], "new_password": "ThirdPassword321"})
    assert len(notices) == 2


def test_notice_failure_does_not_undo_the_change(monkeypatch):
    from app.services.email import EmailDeliveryError

    def boom(**kw):
        raise EmailDeliveryError("down")
    monkeypatch.setattr("app.api.auth.send_password_changed_email", boom)
    client, email = _account()
    assert client.post("/api/v1/auth/change-password",
                       json={"current_password": PASSWORD, "new_password": NEW_PASSWORD}).status_code == 204
    assert TestClient(app).post("/api/v1/auth/login", json={"email": email, "password": NEW_PASSWORD}).status_code == 200
