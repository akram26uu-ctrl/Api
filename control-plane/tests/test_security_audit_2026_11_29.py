"""Security review 2026-11-29: owner-only credentials, stale invitations, unverified sign-up takeover."""
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient

from app.core import permissions as perms
from app.core.config import settings
from app.main import app
from tests.test_team import PASSWORD, _invite, _join, _owner, _provisioning, _token, mails  # noqa: F401


def test_only_the_owner_mints_keys_or_adds_webhooks():
    oid = "123e4567-e89b-12d3-a456-426614174000"
    admin = perms.ROLE_PRESETS["admin"]

    class Member:
        role = "admin"
        permissions = list(admin)

    for method, path in (("POST", "/api-keys"), ("POST", f"/api-keys/{oid}/rotate"), ("POST", "/webhooks")):
        assert perms.allows(Member, path, method) == (False, perms.OWNER), path
    # Reading, revoking and pausing stay with developers.manage.
    for method, path in (("GET", "/api-keys"), ("POST", f"/api-keys/{oid}/revoke"), ("GET", "/webhooks"),
                         ("POST", f"/webhooks/{oid}/disable"), ("POST", f"/webhooks/{oid}/test")):
        assert perms.allows(Member, path, method) == (True, None), path


def test_invitation_dies_with_its_inviters_access(mails, monkeypatch):
    owner = _owner()
    manager, _ = _join(_token(_invite(owner, "admin").json()["invite_url"]), first="Mgr")
    pending = manager.post("/api/v1/auth/team/invitations", json={"email": f"x-{uuid4().hex[:8]}@example.com", "role": "admin"})
    assert pending.status_code == 201, pending.text
    token = _token(pending.json()["invite_url"])

    row = next(m for m in owner.get("/api/v1/auth/team").json()["members"] if m["role"] == "admin")
    assert owner.patch(f"/api/v1/auth/team/members/{row['id']}", json={"role": "viewer"}).status_code == 200
    _, joined = _join(token)
    assert joined.status_code == 400  # downgraded inviter: the invitation no longer works

    assert owner.delete(f"/api/v1/auth/team/members/{row['id']}").status_code == 204
    _, joined = _join(token)
    assert joined.status_code == 400  # removed inviter

    # The owner's own invitations are unaffected.
    _, ok = _join(_token(_invite(owner, "viewer").json()["invite_url"]))
    assert ok.status_code == 200, ok.text


def test_unverified_signup_belongs_to_the_last_registrant(monkeypatch):
    sent = []
    monkeypatch.setattr(settings, "require_email_verification", True)
    monkeypatch.setattr("app.api.auth.send_verification_email", lambda **kw: sent.append(kw) or True)
    email = f"victim-{uuid4().hex[:8]}@example.com"
    body = {"email": email, "first_name": "A", "last_name": "B", "organization_name": "Squat"}

    attacker = TestClient(app)
    assert attacker.post("/api/v1/auth/register", json={**body, "password": "AttackerPass123"}).status_code == 201
    first_token = sent[-1]["token"]

    victim = TestClient(app)
    r = victim.post("/api/v1/auth/register", json={**body, "password": PASSWORD, "organization_name": "Real shop"})
    assert r.status_code == 201, r.text
    assert victim.post("/api/v1/auth/verify-email", json={"token": first_token}).status_code == 400  # old link killed
    verified = victim.post("/api/v1/auth/verify-email", json={"token": sent[-1]["token"]})
    assert verified.status_code == 200, verified.text
    assert verified.json()["organization"]["name"] == "Real shop"

    assert TestClient(app).post("/api/v1/auth/login", json={"email": email, "password": "AttackerPass123"}).status_code == 401
    assert TestClient(app).post("/api/v1/auth/login", json={"email": email, "password": PASSWORD}).status_code == 200
    # Once verified, the address is taken for good.
    assert attacker.post("/api/v1/auth/register", json={**body, "password": "AttackerPass123"}).status_code == 409
