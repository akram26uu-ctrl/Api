"""The proxy tells the API which team member is acting (D18) and never forwards
an identity the browser made up."""
from urllib.parse import unquote
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient

from app.core import permissions as perms
from app.core.config import settings
from app.main import app
from app.services.ordium_api import OrdiumProvisioningClient

PASSWORD = "StrongPassword123"


@pytest.fixture(autouse=True)
def _provisioning(monkeypatch):
    from app.api import auth as auth_module
    auth_module._RATE_BUCKETS.clear()
    monkeypatch.setattr(settings, "require_email_verification", False)
    monkeypatch.setattr(OrdiumProvisioningClient, "provision_merchant", lambda self, **kw: uuid4())
    monkeypatch.setattr(OrdiumProvisioningClient, "activate_merchant", lambda self, merchant_id: None)
    monkeypatch.setattr(OrdiumProvisioningClient, "ensure_store", lambda self, merchant_id: (uuid4(), "Store"))
    monkeypatch.setattr(OrdiumProvisioningClient, "create_dashboard_key",
                        lambda self, merchant_id, environment="test": (uuid4(), f"ordium_{environment}_dash"))
    monkeypatch.setattr(OrdiumProvisioningClient, "revoke_api_key", lambda self, merchant_id, api_key_id: None)
    monkeypatch.setattr("app.api.team.send_team_invitation_email", lambda **kw: True)


@pytest.fixture
def upstream(monkeypatch):
    calls = []

    class Upstream:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def request(self, method, url, headers=None, **kw):
            calls.append({"method": method, "url": url, "headers": dict(headers or {})})
            return httpx.Response(200, json={"ok": True})

    monkeypatch.setattr("app.api.dashboard_proxy.httpx.AsyncClient", Upstream)
    return calls


def _register(first="Owner", last="One"):
    client = TestClient(app)
    r = client.post("/api/v1/auth/register", json={
        "email": f"owner-{uuid4().hex[:8]}@example.com", "password": PASSWORD,
        "first_name": first, "last_name": last, "organization_name": "Shop"})
    assert r.status_code == 201, r.text
    return client


SPOOF = {"X-Ordium-Actor-Id": "owner", "X-Ordium-Actor-Name": "Boss",
         "X-Ordium-Actor-Name-Encoded": "Boss", "X-ORDIUM-Internal-Key": "browser-guess"}


def test_proxy_sets_actor_and_strips_browser_actor_headers(upstream):
    owner = _register("سارة", "بن علي")
    assert owner.get("/api/v1/dashboard/confirmation/queue",
                     headers={**SPOOF, "X-Ordium-Workspace": "queue"}).status_code == 200
    sent = upstream[-1]["headers"]
    assert sent["X-Ordium-Workspace"] == "queue"  # the queue UI's opt-in reaches the API
    assert sent["X-Ordium-Actor-Id"] == "owner"
    assert unquote(sent["X-Ordium-Actor-Name-Encoded"]) == "سارة بن علي"
    assert "X-Ordium-Actor-Name" not in sent  # non-latin-1 name travels only encoded
    assert sent["X-ORDIUM-Internal-Key"] == settings.ordium_internal_shared_secret
    for value in sent.values():
        value.encode("latin-1")  # every header value is transport-safe

    # A team member is identified by their membership id, whatever the browser claims.
    invite = owner.post("/api/v1/auth/team/invitations",
                        json={"email": f"m-{uuid4().hex[:8]}@example.com", "role": "confirmation"}).json()
    member = TestClient(app)
    joined = member.post("/api/v1/auth/team/invitations/accept", json={
        "token": invite["invite_url"].split("token=", 1)[1], "first_name": "Karim\r\nX-Evil: 1",
        "last_name": "Agent", "password": PASSWORD})
    assert joined.status_code == 200, joined.text
    oid = "123e4567-e89b-12d3-a456-426614174000"
    assert member.post(f"/api/v1/dashboard/orders/{oid}/claim", headers=SPOOF).status_code == 200
    sent = upstream[-1]["headers"]
    from app.db import SessionLocal
    from app.models.membership import Membership
    from app.models.user import User
    from sqlalchemy import select
    with SessionLocal() as db:
        user = db.scalar(select(User).where(User.first_name.like("Karim%")).order_by(User.created_at.desc()))
        membership = db.scalar(select(Membership).where(Membership.user_id == user.id))
    assert sent["X-Ordium-Actor-Id"] == str(membership.id) != "owner"
    name = unquote(sent["X-Ordium-Actor-Name-Encoded"])
    assert "\r" not in name and "\n" not in name and name.startswith("Karim")
    assert sent["X-Ordium-Actor-Name"] == name  # ASCII names also travel plain
    assert sent["X-ORDIUM-Internal-Key"] == settings.ordium_internal_shared_secret


def test_confirmation_workspace_routes_and_permissions(upstream):
    from app.api.dashboard_proxy import _allowed
    oid = "123e4567-e89b-12d3-a456-426614174000"
    assert _allowed("/confirmation/queue") and _allowed("/confirmation/queue/next")
    assert _allowed(f"/orders/{oid}/claim") and _allowed(f"/orders/{oid}/assignee")
    assert not _allowed("/confirmation/queue/other")
    assert perms.required_for("/confirmation/queue", "GET") == {perms.ORDERS_VIEW}
    assert perms.required_for("/confirmation/queue/next", "POST") == {perms.ORDERS_CONFIRM}
    assert perms.required_for(f"/orders/{oid}/claim", "POST") == {perms.ORDERS_CONFIRM}
    assert perms.required_for(f"/orders/{oid}/claim", "DELETE") == {perms.ORDERS_CONFIRM}
    assert perms.required_for(f"/orders/{oid}/assignee", "PUT") == {perms.ORDERS_CONFIRM}

    # The store selector reaches the queue endpoints too.
    owner = _register()
    owner.get("/api/v1/dashboard/confirmation/queue?scope=all", headers={"X-Ordium-Store-ID": oid})
    assert f"store_id={oid}" in upstream[-1]["url"]
