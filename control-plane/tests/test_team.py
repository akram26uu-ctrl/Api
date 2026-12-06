"""Team members: invitations, per-member permissions enforced at the dashboard proxy."""
from uuid import UUID, uuid4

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
    auth_module._RATE_BUCKETS.clear()  # each test starts with fresh rate-limit windows
    monkeypatch.setattr(settings, "require_email_verification", False)
    monkeypatch.setattr(OrdiumProvisioningClient, "provision_merchant", lambda self, **kw: uuid4())
    monkeypatch.setattr(OrdiumProvisioningClient, "activate_merchant", lambda self, merchant_id: None)
    monkeypatch.setattr(OrdiumProvisioningClient, "ensure_store", lambda self, merchant_id: (uuid4(), "Store"))
    monkeypatch.setattr(OrdiumProvisioningClient, "create_dashboard_key",
                        lambda self, merchant_id, environment="test": (uuid4(), f"ordium_{environment}_dash"))
    revoked = []
    monkeypatch.setattr(OrdiumProvisioningClient, "revoke_api_key",
                        lambda self, merchant_id, api_key_id: revoked.append(api_key_id))
    return revoked


@pytest.fixture
def mails(monkeypatch):
    sent = []
    monkeypatch.setattr("app.api.team.send_team_invitation_email", lambda **kw: sent.append(kw) or True)
    return sent


def _owner():
    client = TestClient(app)
    r = client.post("/api/v1/auth/register", json={
        "email": f"owner-{uuid4().hex[:8]}@example.com", "password": PASSWORD,
        "first_name": "Owner", "last_name": "One", "organization_name": "Shop"})
    assert r.status_code == 201, r.text
    return client


def _token(url: str) -> str:
    return url.split("token=", 1)[1]


def _invite(client, role="confirmation", permissions=None, email=None):
    body = {"email": email or f"m-{uuid4().hex[:8]}@example.com", "role": role}
    if permissions is not None:
        body["permissions"] = permissions
    return client.post("/api/v1/auth/team/invitations", json=body)


def _join(token, first="Sara"):
    member = TestClient(app)
    r = member.post("/api/v1/auth/team/invitations/accept", json={
        "token": token, "first_name": first, "last_name": "Agent", "password": PASSWORD})
    return member, r


def test_owner_invites_and_member_joins_with_preset(mails):
    owner = _owner()
    r = _invite(owner, "confirmation")
    assert r.status_code == 201, r.text
    inv = r.json()
    assert inv["permissions"] == ["orders.view", "orders.confirm"] and inv["status"] == "pending"
    assert mails[-1]["link"] == inv["invite_url"] and mails[-1]["organization_name"] == "Shop"

    lookup = owner.post("/api/v1/auth/team/invitations/lookup", json={"token": _token(inv["invite_url"])})
    assert lookup.json()["organization_name"] == "Shop" and lookup.json()["role"] == "confirmation"

    member, joined = _join(_token(inv["invite_url"]))
    assert joined.status_code == 200, joined.text
    assert joined.json()["role"] == "confirmation"
    assert joined.json()["permissions"] == ["orders.confirm", "orders.view"]
    assert member.get("/api/v1/auth/me").json()["user"]["status"] == "active"

    # The token is single-use.
    _, again = _join(_token(inv["invite_url"]), first="Other")
    assert again.status_code == 400

    team = owner.get("/api/v1/auth/team").json()
    assert {m["role"] for m in team["members"]} == {"owner", "confirmation"}
    assert team["invitations"] == []


def test_proxy_enforces_member_permissions(mails, monkeypatch):
    import httpx

    calls = []

    class Upstream:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def request(self, method, url, **kw):
            calls.append((method, url))
            return httpx.Response(200, json={"ok": True})

    monkeypatch.setattr("app.api.dashboard_proxy.httpx.AsyncClient", Upstream)
    owner = _owner()
    member, _ = _join(_token(_invite(owner, "confirmation").json()["invite_url"]))
    oid = "123e4567-e89b-12d3-a456-426614174000"

    assert member.get("/api/v1/dashboard/orders").status_code == 200
    assert member.post(f"/api/v1/dashboard/orders/{oid}/outcome", json={}).status_code == 200
    for method, path in (("GET", "/orders/export"), ("GET", "/billing/catalog"), ("PUT", "/risk-profile"),
                         ("GET", "/api-keys"), ("GET", "/metrics/summary"), ("POST", "/shipping/carriers"),
                         ("POST", "/orders"), ("GET", "/integrations/connections")):
        r = member.request(method, f"/api/v1/dashboard{path}", json={})
        assert r.status_code == 403, (method, path)
        assert r.json()["detail"].startswith("permission_denied:")
    assert owner.get("/api/v1/dashboard/billing/catalog").status_code == 200


def test_edit_by_viewer_forbidden(mails, monkeypatch):
    """PATCH /orders/{id} (editing during confirmation) needs orders.confirm."""
    import httpx

    calls = []

    class Upstream:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def request(self, method, url, **kw):
            calls.append((method, url))
            return httpx.Response(200, json={"ok": True})

    monkeypatch.setattr("app.api.dashboard_proxy.httpx.AsyncClient", Upstream)
    oid = "123e4567-e89b-12d3-a456-426614174000"
    assert perms.required_for(f"/orders/{oid}", "PATCH") == frozenset({perms.ORDERS_CONFIRM})
    owner = _owner()
    viewer, _ = _join(_token(_invite(owner, "viewer").json()["invite_url"]))
    denied = viewer.patch(f"/api/v1/dashboard/orders/{oid}", json={"first_name": "X"})
    assert denied.status_code == 403 and denied.json()["detail"].startswith("permission_denied:")
    assert not any(method == "PATCH" for method, _ in calls)
    assert viewer.get(f"/api/v1/dashboard/orders/{oid}").status_code == 200
    agent, _ = _join(_token(_invite(owner, "confirmation").json()["invite_url"]), first="Agent")
    assert agent.patch(f"/api/v1/dashboard/orders/{oid}", json={"first_name": "X"}).status_code == 200
    assert ("PATCH" in {method for method, _ in calls})


def test_every_allowed_dashboard_path_has_a_permission_rule():
    from app.api.dashboard_proxy import _allowed
    uuid = "123e4567-e89b-12d3-a456-426614174000"
    samples = [
        "/orders", f"/orders/{uuid}", f"/orders/{uuid}/outcome", f"/orders/{uuid}/confirmation-attempts", "/orders/export",
        "/phone-lists", "/phone-lists/lookup", f"/phone-lists/{uuid}", "/order-confirmations/metrics", "/order-confirmations/agents",
        "/order-confirmations/cancel-reasons", "/analytics/report",
        "/confirmation-settings", "/metrics/summary", "/api-keys", f"/api-keys/{uuid}/rotate", "/stores", f"/stores/{uuid}",
        "/webhooks", f"/webhooks/{uuid}/test", "/integrations/connections", "/risk-profile", "/usage", "/risk-features",
        "/identity-graph", "/notifications", "/notifications/summary", "/audit-logs", "/shipping/carriers",
        "/shipping/routes", "/shipping/settings", "/shipping/shipments", "/shipping/next-pickups", "/shipping/pending",
        f"/shipping/pending/{uuid}/approve", "/inventory/stock", "/inventory/products", "/billing/catalog",
        "/confirmation/queue", "/confirmation/queue/next", f"/orders/{uuid}/claim", f"/orders/{uuid}/assignee",
        "/geo/wilayas",
    ]
    for path in samples:
        assert _allowed(path), path
        for method in ("GET", "POST"):
            assert perms.required_for(path, method) is not None, (path, method)
    # Wilaya/commune lists for order editing: read with orders.view, like the orders themselves.
    assert perms.required_for("/geo/wilayas", "GET") == frozenset({perms.ORDERS_VIEW})


def test_managers_cannot_escalate_or_touch_the_owner(mails):
    owner = _owner()
    # An admin (no billing) cannot grant billing, nor act on the owner.
    admin, _ = _join(_token(_invite(owner, "admin").json()["invite_url"]), first="Admin")
    r = _invite(admin, "custom", ["orders.view", "billing.manage"])
    assert r.status_code == 403 and r.json()["detail"] == "cannot_grant:billing.manage"
    team = admin.get("/api/v1/auth/team").json()
    owner_row = next(m for m in team["members"] if m["is_owner"])
    me_row = next(m for m in team["members"] if m["is_you"])
    assert admin.delete(f"/api/v1/auth/team/members/{owner_row['id']}").status_code == 403
    assert admin.patch(f"/api/v1/auth/team/members/{me_row['id']}", json={"role": "viewer"}).status_code == 403

    # A confirmation agent has no team access at all.
    agent, _ = _join(_token(_invite(owner, "confirmation").json()["invite_url"]), first="Agent")
    assert agent.get("/api/v1/auth/team").status_code == 403
    assert _invite(agent).status_code == 403

    # Only the owner can grant billing; custom with no permissions is refused.
    assert _invite(owner, "custom", ["orders.view", "billing.manage"]).status_code == 201
    assert _invite(owner, "custom", []).status_code == 422
    assert _invite(owner, "custom", ["root.everything"]).status_code == 422


def test_edit_and_remove_member(mails, _provisioning):
    owner = _owner()
    member, _ = _join(_token(_invite(owner, "viewer").json()["invite_url"]))
    row = next(m for m in owner.get("/api/v1/auth/team").json()["members"] if not m["is_owner"])

    updated = owner.patch(f"/api/v1/auth/team/members/{row['id']}", json={"role": "shipping"})
    assert updated.status_code == 200 and "shipping.manage" in updated.json()["permissions"]
    assert member.get("/api/v1/auth/me").json()["permissions"] == ["inventory.manage", "orders.view", "shipping.manage"]

    assert owner.delete(f"/api/v1/auth/team/members/{row['id']}").status_code == 204
    assert len(_provisioning) == 2  # both dashboard keys revoked at the API
    assert member.get("/api/v1/auth/me").status_code == 401
    # The address can be invited again.
    assert _invite(owner, "viewer", email=row["email"]).status_code == 201


def test_invitation_rules(mails):
    owner = _owner()
    me = owner.get("/api/v1/auth/me").json()["user"]["email"]
    assert _invite(owner, email=me).status_code == 409  # already has an account

    first = _invite(owner, email="dup@example.com").json()
    second = _invite(owner, email="dup@example.com").json()
    _, old = _join(_token(first["invite_url"]))
    assert old.status_code == 400  # replaced by the newer invitation

    resent = owner.post(f"/api/v1/auth/team/invitations/{second['id']}/resend").json()
    _, stale = _join(_token(second["invite_url"]))
    assert stale.status_code == 400  # resending voids the previous link
    assert owner.delete(f"/api/v1/auth/team/invitations/{second['id']}").status_code == 204
    _, revoked = _join(_token(resent["invite_url"]))
    assert revoked.status_code == 400

    other_owner = _owner()
    assert other_owner.delete(f"/api/v1/auth/team/invitations/{second['id']}").status_code == 404


def test_member_cannot_edit_organisation_details(mails):
    owner = _owner()
    member, _ = _join(_token(_invite(owner, "confirmation").json()["invite_url"]))
    r = member.patch("/api/v1/auth/account", json={
        "first_name": "New", "last_name": "Name", "organization_name": "Hijacked", "country": "Algeria"})
    assert r.status_code == 200
    assert r.json()["user"]["first_name"] == "New"
    assert r.json()["organization"]["name"] == "Shop"


def test_production_never_shows_the_invitation_link(mails, monkeypatch):
    owner = _owner()
    monkeypatch.setattr(settings, "environment", "production")
    r = _invite(owner)
    assert r.status_code == 201 and r.json()["invite_url"] is None and r.json()["emailed"] is True
    assert "token=" in mails[-1]["link"]  # the token travels by email only

    # A failed email is an error, not a silent copyable link.
    monkeypatch.setattr("app.api.team.send_team_invitation_email", lambda **kw: False)
    failed = _invite(owner, email="nomail@example.com")
    assert failed.status_code == 503 and failed.json()["detail"] == "invitation_email_failed"
    monkeypatch.setattr(settings, "environment", "test")
    pending = [i["email"] for i in owner.get("/api/v1/auth/team").json()["invitations"]]
    assert "nomail@example.com" not in pending


def test_role_label_follows_the_permissions(mails):
    owner = _owner()
    r = _invite(owner, "confirmation", ["orders.view", "orders.confirm", "orders.export"])
    assert r.json()["role"] == "custom"
    exact = _invite(owner, "viewer", ["analytics.view", "orders.view"])
    assert exact.json()["role"] == "viewer"
