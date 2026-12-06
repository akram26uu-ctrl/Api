"""Sign in / sign up with Google (OIDC + PKCE), with Google simulated by a local RSA key."""
import base64
import hashlib
import json
import time
from urllib.parse import parse_qs, urlsplit
from uuid import UUID, uuid4

import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core.config import settings
from app.db import SessionLocal
from app.main import app
from app.models.oauth_identity import OAuthIdentity
from app.models.organization import Organization
from app.models.user import User
from app.services import google_oidc
from app.services.ordium_api import OrdiumProvisioningClient

CLIENT_ID = "test-client.apps.googleusercontent.com"
PASSWORD = "StrongPassword123"
_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
_KID = "test-kid"


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _jwks():
    numbers = _KEY.public_key().public_numbers()
    n = numbers.n.to_bytes((numbers.n.bit_length() + 7) // 8, "big")
    e = numbers.e.to_bytes((numbers.e.bit_length() + 7) // 8, "big")
    return {"keys": [{"kty": "RSA", "kid": _KID, "alg": "RS256", "n": _b64(n), "e": _b64(e)}]}


def _id_token(claims: dict, key=None, kid=_KID, alg="RS256") -> str:
    header = _b64(json.dumps({"alg": alg, "kid": kid, "typ": "JWT"}).encode())
    payload = _b64(json.dumps(claims).encode())
    signature = (key or _KEY).sign(f"{header}.{payload}".encode(), padding.PKCS1v15(), hashes.SHA256())
    return f"{header}.{payload}.{_b64(signature)}"


class FakeGoogle:
    """Plays Google's token endpoint: remembers the PKCE challenge and nonce of each flow."""

    def __init__(self):
        self.challenge = None
        self.nonce = None
        self.claims = {}
        self.token_override = None
        self.exchanges = []

    def authorize(self, url: str) -> str:
        query = parse_qs(urlsplit(url).query)
        assert query["code_challenge_method"] == ["S256"]
        assert query["client_id"] == [CLIENT_ID]
        assert query["redirect_uri"] == [settings.google_redirect_uri]
        assert "openid" in query["scope"][0].split()
        self.challenge = query["code_challenge"][0]
        self.nonce = query["nonce"][0]
        return query["state"][0]

    def exchange(self, code: str, verifier: str) -> dict:
        self.exchanges.append(code)
        challenge = _b64(hashlib.sha256(verifier.encode()).digest())
        if challenge != self.challenge:
            raise google_oidc.GoogleAuthError("PKCE verifier mismatch")
        now = int(time.time())
        claims = {"iss": "https://accounts.google.com", "aud": CLIENT_ID, "sub": "g-123", "email": "new@example.com",
                  "email_verified": True, "given_name": "Amina", "family_name": "Kaci", "iat": now, "exp": now + 600,
                  "nonce": self.nonce}
        claims.update(self.claims)
        return {"id_token": self.token_override or _id_token(claims), "access_token": "x"}


@pytest.fixture(autouse=True)
def _setup(monkeypatch):
    from app.api import auth as auth_module
    auth_module._RATE_BUCKETS.clear()
    monkeypatch.setattr(settings, "require_email_verification", False)
    monkeypatch.setattr(settings, "google_client_id", CLIENT_ID)
    monkeypatch.setattr(settings, "google_client_secret", "test-secret")
    monkeypatch.setattr(OrdiumProvisioningClient, "provision_merchant", lambda self, **kw: uuid4())
    monkeypatch.setattr(OrdiumProvisioningClient, "activate_merchant", lambda self, merchant_id: None)
    monkeypatch.setattr(OrdiumProvisioningClient, "ensure_store", lambda self, merchant_id: (uuid4(), "Store"))
    monkeypatch.setattr(OrdiumProvisioningClient, "create_dashboard_key",
                        lambda self, merchant_id, environment="test": (uuid4(), f"ordium_{environment}_dash"))
    monkeypatch.setattr(OrdiumProvisioningClient, "revoke_api_key", lambda self, merchant_id, api_key_id: None)
    google_oidc._jwks_cache.update(keys=None, fetched=0.0)
    monkeypatch.setattr(google_oidc, "fetch_jwks", _jwks)
    fake = FakeGoogle()
    monkeypatch.setattr(google_oidc, "exchange_code", fake.exchange)
    return fake


@pytest.fixture
def google(_setup):
    return _setup


def _unique_sub(google):
    google.claims["sub"] = f"g-{uuid4().hex}"


def _start(client, google) -> str:
    r = client.post("/api/v1/auth/google/start")
    assert r.status_code == 200, r.text
    return google.authorize(r.json()["authorization_url"])


def _callback(client, google, state=None, code="auth-code"):
    state = state if state is not None else _start(client, google)
    return client.post("/api/v1/auth/google/callback", json={"code": code, "state": state})


STORE = {"first_name": "Amina", "last_name": "Kaci", "organization_name": "Amina Store", "wilaya": "16",
         "city": "Alger", "monthly_orders": "100_500", "business_type": "direct_ecommerce", "phone": "+213555000111"}


def _register_password_user(email: str, verified: bool):
    client = TestClient(app)
    r = client.post("/api/v1/auth/register", json={"email": email, "password": PASSWORD, "first_name": "Old",
                                                   "last_name": "User", "organization_name": "Old Shop"})
    assert r.status_code == 201, r.text
    with SessionLocal() as db:
        user = db.scalar(select(User).where(User.email == email))
        if verified:
            from datetime import datetime, timezone
            user.email_verified_at = datetime.now(timezone.utc)
        else:
            user.status = "pending_verification"
            user.email_verified_at = None
        db.commit()


def test_providers_reflects_configuration(monkeypatch):
    client = TestClient(app)
    assert client.get("/api/v1/auth/providers").json() == {"google": True}
    monkeypatch.setattr(settings, "google_client_secret", "")
    assert client.get("/api/v1/auth/providers").json() == {"google": False}
    assert client.post("/api/v1/auth/google/start").status_code == 404


def test_start_uses_pkce_s256_and_sets_flow_cookie(google):
    client = TestClient(app)
    r = client.post("/api/v1/auth/google/start")
    url = r.json()["authorization_url"]
    assert url.startswith(google_oidc.AUTHORIZATION_ENDPOINT)
    query = parse_qs(urlsplit(url).query)
    assert len(query["code_challenge"][0]) >= 43 and "code_verifier" not in query
    cookie = r.headers["set-cookie"]
    assert "ordium_google_flow=" in cookie and "HttpOnly" in cookie and "samesite=lax" in cookie.lower()
    # The verifier never leaves the server in clear text.
    assert query["state"][0] not in cookie


def test_new_merchant_must_complete_store_form_before_account_exists(google):
    _unique_sub(google)
    google.claims["email"] = email = f"new-{uuid4().hex[:8]}@example.com"
    client = TestClient(app)
    r = _callback(client, google)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "signup_required"
    assert body["profile"] == {"email": email, "first_name": "Amina", "last_name": "Kaci"}
    with SessionLocal() as db:
        assert db.scalar(select(User).where(User.email == email)) is None
    assert client.get("/api/v1/auth/me").status_code == 401
    assert client.get("/api/v1/auth/google/pending").json()["email"] == email

    r = client.post("/api/v1/auth/google/complete", json=STORE)
    assert r.status_code == 201, r.text
    assert r.json()["user"]["email"] == email
    me = client.get("/api/v1/auth/me")
    assert me.status_code == 200 and me.json()["role"] == "owner"
    with SessionLocal() as db:
        user = db.scalar(select(User).where(User.email == email))
        assert user.status == "active" and user.email_verified_at is not None
        org = db.scalar(select(Organization).where(Organization.merchant_id == UUID(me.json()["organization"]["merchant_id"])))
        assert (org.name, org.wilaya, org.monthly_orders) == ("Amina Store", "16", "100_500")
        assert db.scalar(select(OAuthIdentity).where(OAuthIdentity.user_id == user.id)).subject == google.claims["sub"]
    # The pending profile is single-use.
    assert client.post("/api/v1/auth/google/complete", json=STORE).status_code == 400

    # Next time Google signs straight in.
    again = TestClient(app)
    r = _callback(again, google)
    assert r.json()["status"] == "signed_in"
    assert again.get("/api/v1/auth/me").json()["user"]["email"] == email


def test_google_user_cannot_sign_in_with_a_password(google):
    _unique_sub(google)
    google.claims["email"] = email = f"nopw-{uuid4().hex[:8]}@example.com"
    client = TestClient(app)
    _callback(client, google)
    assert client.post("/api/v1/auth/google/complete", json=STORE).status_code == 201
    r = TestClient(app).post("/api/v1/auth/login", json={"email": email, "password": PASSWORD})
    assert r.status_code == 401


def test_complete_requires_store_fields_and_pending_profile(google):
    client = TestClient(app)
    assert client.post("/api/v1/auth/google/complete", json=STORE).status_code == 400
    _unique_sub(google)
    google.claims["email"] = f"x-{uuid4().hex[:8]}@example.com"
    _callback(client, google)
    bad = dict(STORE, organization_name=" ")
    assert client.post("/api/v1/auth/google/complete", json=bad).status_code == 422


def test_forged_pending_cookie_is_rejected(google):
    client = TestClient(app)
    client.cookies.set("ordium_google_signup", "not-a-real-token")
    assert client.post("/api/v1/auth/google/complete", json=STORE).status_code == 400
    assert client.get("/api/v1/auth/google/pending").status_code == 404


def test_verified_existing_account_is_linked(google):
    email = f"verified-{uuid4().hex[:8]}@example.com"
    _register_password_user(email, verified=True)
    _unique_sub(google)
    google.claims["email"] = email.upper()  # emails compare case-insensitively
    client = TestClient(app)
    r = _callback(client, google)
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "signed_in"
    assert client.get("/api/v1/auth/me").json()["user"]["email"] == email
    with SessionLocal() as db:
        user = db.scalar(select(User).where(User.email == email))
        assert db.scalar(select(OAuthIdentity).where(OAuthIdentity.user_id == user.id)) is not None
    # The password still works.
    assert TestClient(app).post("/api/v1/auth/login", json={"email": email, "password": PASSWORD}).status_code == 200


def test_unconfirmed_signup_is_taken_over_not_linked(google, monkeypatch):
    """Someone registered this address with their own password and never confirmed it.
    Google proves the real owner: the Google sign-up takes the address over, and nothing the
    squatter set up (password, emailed verification link) keeps working."""
    monkeypatch.setattr(settings, "require_email_verification", True)
    monkeypatch.setattr(settings, "environment", "test")
    email = f"pending-{uuid4().hex[:8]}@example.com"
    squatter = TestClient(app)
    r = squatter.post("/api/v1/auth/register", json={"email": email, "password": PASSWORD, "first_name": "Sq",
                                                     "last_name": "Uatter", "organization_name": "Squat"})
    assert r.status_code == 201
    squatter_link = r.json()["verification_token"]
    _unique_sub(google)
    google.claims["email"] = email
    client = TestClient(app)
    r = _callback(client, google)
    assert r.status_code == 200 and r.json()["status"] == "signup_required"
    assert client.get("/api/v1/auth/me").status_code == 401  # nothing signed in before the form
    r = client.post("/api/v1/auth/google/complete", json=STORE)
    assert r.status_code == 201, r.text
    assert client.get("/api/v1/auth/me").json()["organization"]["name"] == "Amina Store"
    with SessionLocal() as db:
        users = db.scalars(select(User).where(User.email == email)).all()
        assert len(users) == 1 and users[0].status == "active" and users[0].first_name == "Amina"
        assert db.scalar(select(OAuthIdentity).where(OAuthIdentity.user_id == users[0].id)).subject == google.claims["sub"]
    # The squatter's password and emailed link are dead.
    assert TestClient(app).post("/api/v1/auth/login", json={"email": email, "password": PASSWORD}).status_code == 401
    assert TestClient(app).post("/api/v1/auth/verify-email", json={"token": squatter_link}).status_code == 400


def test_confirmed_meanwhile_signup_is_not_taken_over(google, monkeypatch):
    """If the pending sign-up gets confirmed between Google's callback and the store form, the
    form must not take over a now-real account."""
    monkeypatch.setattr(settings, "require_email_verification", True)
    email = f"pending2-{uuid4().hex[:8]}@example.com"
    assert TestClient(app).post("/api/v1/auth/register", json={
        "email": email, "password": PASSWORD, "first_name": "Sq", "last_name": "U",
        "organization_name": "Squat"}).status_code == 201
    _unique_sub(google)
    google.claims["email"] = email
    client = TestClient(app)
    assert _callback(client, google).json()["status"] == "signup_required"
    with SessionLocal() as db:
        from datetime import datetime, timezone
        user = db.scalar(select(User).where(User.email == email))
        user.status, user.email_verified_at = "active", datetime.now(timezone.utc)
        db.commit()
    assert client.post("/api/v1/auth/google/complete", json=STORE).status_code == 409


def test_linking_sends_a_security_notice(google, monkeypatch):
    sent = []
    monkeypatch.setattr("app.api.google_auth.send_google_linked_email", lambda **kw: sent.append(kw))
    email = f"verified-{uuid4().hex[:8]}@example.com"
    _register_password_user(email, verified=True)
    _unique_sub(google)
    google.claims["email"] = email
    assert _callback(TestClient(app), google).json()["status"] == "signed_in"
    assert [m["recipient"] for m in sent] == [email]
    # Signing in again with the linked identity does not re-send it.
    assert _callback(TestClient(app), google).json()["status"] == "signed_in"
    assert len(sent) == 1


def test_account_with_a_different_google_identity_is_not_relinked(google):
    email = f"twice-{uuid4().hex[:8]}@example.com"
    _register_password_user(email, verified=True)
    google.claims.update(sub=f"g-{uuid4().hex}", email=email)
    assert _callback(TestClient(app), google).json()["status"] == "signed_in"
    google.claims["sub"] = f"g-{uuid4().hex}"
    r = _callback(TestClient(app), google)
    assert r.status_code == 409 and r.json()["detail"] == "google_linked_elsewhere"


def test_google_email_must_be_verified(google):
    _unique_sub(google)
    google.claims.update(email=f"u-{uuid4().hex[:8]}@example.com", email_verified=False)
    r = _callback(TestClient(app), google)
    assert r.status_code == 403 and r.json()["detail"] == "google_email_unverified"


def test_state_must_match_this_browser(google):
    client = TestClient(app)
    _start(client, google)
    r = client.post("/api/v1/auth/google/callback", json={"code": "c", "state": "a" * 43})
    assert r.status_code == 400 and r.json()["detail"] == "invalid_state"
    # A state started in another browser (login CSRF) is refused too.
    attacker = TestClient(app)
    state = _start(attacker, google)
    assert TestClient(app).post("/api/v1/auth/google/callback", json={"code": "c", "state": state}).status_code == 400
    assert google.exchanges == []


def test_flow_cookie_is_single_use(google):
    _unique_sub(google)
    google.claims["email"] = f"once-{uuid4().hex[:8]}@example.com"
    client = TestClient(app)
    state = _start(client, google)
    assert _callback(client, google, state=state).status_code == 200
    assert _callback(client, google, state=state).status_code == 400


def test_expired_flow_is_rejected(google, monkeypatch):
    from app.api import google_auth
    client = TestClient(app)
    state = _start(client, google)
    monkeypatch.setattr(google_auth, "FLOW_TTL_SECONDS", -1)
    assert _callback(client, google, state=state).status_code == 400


@pytest.mark.parametrize("override", [
    {"aud": "someone-else.apps.googleusercontent.com"},
    {"iss": "https://evil.example.com"},
    {"exp": int(time.time()) - 3600},
    {"nonce": "wrong-nonce"},
])
def test_untrusted_id_tokens_are_rejected(google, override):
    _unique_sub(google)
    google.claims.update(email=f"bad-{uuid4().hex[:8]}@example.com", **override)
    r = _callback(TestClient(app), google)
    assert r.status_code == 401 and r.json()["detail"] == "google_rejected"


def test_token_signed_by_another_key_is_rejected(google):
    other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    now = int(time.time())
    client = TestClient(app)
    state = _start(client, google)
    google.token_override = _id_token({"iss": "https://accounts.google.com", "aud": CLIENT_ID, "sub": "g-x",
                                       "email": "forged@example.com", "email_verified": True, "iat": now,
                                       "exp": now + 600, "nonce": google.nonce}, key=other)
    r = _callback(client, google, state=state)
    assert r.status_code == 401


def test_unsigned_token_is_rejected(google):
    client = TestClient(app)
    state = _start(client, google)
    header = _b64(json.dumps({"alg": "none", "kid": _KID}).encode())
    payload = _b64(json.dumps({"sub": "g-x", "nonce": google.nonce}).encode())
    google.token_override = f"{header}.{payload}."
    assert _callback(client, google, state=state).status_code == 401


def test_google_outage_is_reported_as_unavailable(google, monkeypatch):
    def down(code, verifier):
        raise google_oidc.GoogleUnavailableError("down")
    monkeypatch.setattr(google_oidc, "exchange_code", down)
    r = _callback(TestClient(app), google)
    assert r.status_code == 503 and r.json()["detail"] == "google_unavailable"


def test_cross_origin_callback_is_blocked(google):
    client = TestClient(app)
    state = _start(client, google)
    r = client.post("/api/v1/auth/google/callback", json={"code": "c", "state": state},
                    headers={"Origin": "https://evil.example.com"})
    assert r.status_code == 403


def test_active_account_with_never_verified_email_is_not_linked(google):
    email = f"legacy-{uuid4().hex[:8]}@example.com"
    _register_password_user(email, verified=True)
    with SessionLocal() as db:
        db.scalar(select(User).where(User.email == email)).email_verified_at = None
        db.commit()
    _unique_sub(google)
    google.claims["email"] = email
    r = _callback(TestClient(app), google)
    assert r.status_code == 409 and r.json()["detail"] == "account_password_only"
    with SessionLocal() as db:
        user = db.scalar(select(User).where(User.email == email))
        assert db.scalar(select(OAuthIdentity).where(OAuthIdentity.user_id == user.id)) is None
