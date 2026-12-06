"""Sign in / sign up with Google (OIDC + PKCE).

Flow:
  1. POST /auth/google/start     -> Google URL; state, nonce and PKCE verifier are kept in a
                                    short-lived encrypted HttpOnly cookie bound to this browser.
  2. Google redirects the browser to the web page /auth/google/callback, which POSTs the code
     and state here (POST /auth/google/callback). The ID token is verified, then:
       - a linked Google identity signs in;
       - an existing account whose email is verified is linked, then signs in;
       - an existing account whose email is NOT verified is refused (never linked);
       - an unknown email creates nothing yet: the verified Google profile is kept in an
         encrypted cookie and the merchant completes the store form at /register/google.
  3. POST /auth/google/complete  -> creates the organization and the account, signs in.
"""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import secrets
from datetime import datetime, timezone

from cryptography.fernet import Fernet, InvalidToken
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field, HttpUrl, field_validator
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.auth import _create_dashboard_keys, _dashboard_keys_for_user, _rate_limit, _revoke_presented_session
from app.auth import create_session, session_response, set_session_cookie
from app.core.config import settings
from app.db import get_db
from app.models.email_verification import EmailVerificationToken
from app.models.membership import Membership
from app.models.oauth_identity import OAuthIdentity
from app.models.organization import Organization
from app.models.user import User
from app.services import google_oidc
from app.services.ordium_api import OrdiumApiError, OrdiumProvisioningClient
from app.services.email import EmailDeliveryError, send_google_linked_email
from app.services.passwords import hash_password

router = APIRouter(prefix="/auth", tags=["Auth"])
logger = logging.getLogger(__name__)

PROVIDER = "google"
FLOW_COOKIE = "ordium_google_flow"
SIGNUP_COOKIE = "ordium_google_signup"
FLOW_TTL_SECONDS = 600
SIGNUP_TTL_SECONDS = 1800


def _fernet() -> Fernet:
    # A key of its own (derived with a distinct label) so these cookies can never be
    # confused with the encrypted dashboard credentials.
    material = hashlib.sha256(f"google-oauth:{settings.session_encryption_key}".encode("utf-8")).digest()
    return Fernet(base64.urlsafe_b64encode(material))


def _seal(payload: dict) -> str:
    return _fernet().encrypt(json.dumps(payload).encode("utf-8")).decode("ascii")


def _open(raw: str | None, ttl: int) -> dict | None:
    if not raw:
        return None
    try:
        data = json.loads(_fernet().decrypt(raw.encode("ascii"), ttl=ttl))
    except (InvalidToken, ValueError, UnicodeError):
        return None
    return data if isinstance(data, dict) else None


def _set_cookie(response: Response, name: str, value: str, max_age: int) -> None:
    response.set_cookie(name, value, max_age=max_age, httponly=True, secure=settings.cookie_secure, samesite="lax", path="/")


def _clear_cookie(response: Response, name: str) -> None:
    response.delete_cookie(name, path="/", secure=settings.cookie_secure, httponly=True, samesite="lax")


def _require_enabled() -> None:
    if not settings.google_enabled:
        raise HTTPException(status_code=404, detail="google_disabled")


def _start_dashboard_session(db: Session, request: Request, response: Response, user: User, membership: Membership):
    if membership is None or membership.organization.merchant_id is None:
        raise HTTPException(status_code=403, detail="Organization membership not found")
    try:
        (test_id, test_key), (live_id, live_key) = _dashboard_keys_for_user(
            db, user, OrdiumProvisioningClient(), membership.organization.merchant_id)
    except OrdiumApiError as exc:
        db.rollback()
        raise HTTPException(status_code=503, detail="Unable to create dashboard session") from exc
    session, raw = create_session(db, user, test_id, test_key, live_key)
    session.ordium_live_api_key_id = live_id
    _revoke_presented_session(db, request, keep_id=session.id)
    db.commit()
    set_session_cookie(response, raw)
    return session_response(db, user, membership)


def _squatted_signup(db: Session, user: User) -> Membership | None:
    """The owner membership of a sign-up nobody ever confirmed, or None.

    Such an account proves nothing about the address: anyone can register someone else's
    email with a password of their own. Google has just proved who owns the address, so the
    Google sign-up takes it over (the password, the pending links and the unprovisioned
    workspace details are replaced). Linking is never involved: nothing of the old sign-up
    survives that its creator could use.
    """
    if user.status != "pending_verification" or user.email_verified_at is not None:
        return None
    membership = _first_membership(db, user)
    if membership is None or membership.role != "owner" or membership.organization.merchant_id is not None:
        return None
    return membership


def _first_membership(db: Session, user: User) -> Membership | None:
    return db.scalar(select(Membership).where(Membership.user_id == user.id).order_by(Membership.created_at.asc()))


@router.get("/providers")
def providers():
    return {"google": settings.google_enabled}


@router.post("/google/start")
def google_start(request: Request, response: Response):
    _require_enabled()
    _rate_limit(request, "google-start", 30)
    flow = google_oidc.new_flow()
    _set_cookie(response, FLOW_COOKIE, _seal(flow), FLOW_TTL_SECONDS)
    return {"authorization_url": google_oidc.authorization_url(flow)}


class GoogleCallbackRequest(BaseModel):
    code: str = Field(min_length=1, max_length=2048)
    state: str = Field(min_length=16, max_length=256)


def _email_verified(claims: dict) -> bool:
    value = claims.get("email_verified")
    return value is True or (isinstance(value, str) and value.lower() == "true")


@router.post("/google/callback")
def google_callback(data: GoogleCallbackRequest, request: Request, response: Response, db: Session = Depends(get_db)):
    _require_enabled()
    _rate_limit(request, "google-callback", 20)
    flow = _open(request.cookies.get(FLOW_COOKIE), FLOW_TTL_SECONDS)
    # One attempt per flow: the cookie goes whatever the outcome.
    _clear_cookie(response, FLOW_COOKIE)
    if flow is None or not isinstance(flow.get("state"), str) or not secrets.compare_digest(flow["state"], data.state):
        raise HTTPException(status_code=400, detail="invalid_state")

    try:
        tokens = google_oidc.exchange_code(data.code, flow["verifier"])
        id_token = tokens.get("id_token")
        if not isinstance(id_token, str):
            raise google_oidc.GoogleAuthError("Token response has no ID token")
        claims = google_oidc.verify_id_token(id_token, flow["nonce"])
    except google_oidc.GoogleUnavailableError as exc:
        logger.warning("google sign-in unavailable: %s", exc)
        raise HTTPException(status_code=503, detail="google_unavailable") from exc
    except google_oidc.GoogleAuthError as exc:
        logger.warning("google sign-in rejected: %s", exc)
        raise HTTPException(status_code=401, detail="google_rejected") from exc

    email = str(claims.get("email") or "").strip().lower()
    if not email or not _email_verified(claims):
        raise HTTPException(status_code=403, detail="google_email_unverified")
    subject = claims["sub"]
    now = datetime.now(timezone.utc)

    identity = db.scalar(select(OAuthIdentity).where(OAuthIdentity.provider == PROVIDER, OAuthIdentity.subject == subject))
    if identity is not None:
        user = db.get(User, identity.user_id)
        if user is None or user.status != "active":
            raise HTTPException(status_code=403, detail="account_inactive")
        identity.last_login_at = now
        identity.email = email
        _clear_cookie(response, SIGNUP_COOKIE)
        return {"status": "signed_in", "session": _start_dashboard_session(db, request, response, user, _first_membership(db, user))}

    user = db.scalar(select(User).where(User.email == email))
    if user is not None and _squatted_signup(db, user) is not None:
        user = None  # treated as a new sign-up; /google/complete takes the address over
    if user is not None:
        # Only an account that proved it owns this address may be linked. Linking an
        # unverified one would hand its future owner's workspace to whoever registered it.
        if user.email_verified_at is None:
            # Active accounts from before verification was enforced never proved the address
            # either; they keep password sign-in but are not linked.
            detail = "account_password_only" if user.status == "active" else "account_email_unverified"
            raise HTTPException(status_code=409, detail=detail)
        if user.status != "active":
            raise HTTPException(status_code=403, detail="account_inactive")
        if db.scalar(select(OAuthIdentity.id).where(OAuthIdentity.user_id == user.id, OAuthIdentity.provider == PROVIDER)) is not None:
            raise HTTPException(status_code=409, detail="google_linked_elsewhere")
        db.add(OAuthIdentity(user_id=user.id, provider=PROVIDER, subject=subject, email=email, last_login_at=now))
        db.flush()
        logger.info("google identity linked to existing verified account user_id=%s", user.id)
        _clear_cookie(response, SIGNUP_COOKIE)
        result = {"status": "signed_in", "session": _start_dashboard_session(db, request, response, user, _first_membership(db, user))}
        try:  # best effort: the owner learns that Google can now open this account
            send_google_linked_email(recipient=user.email, first_name=user.first_name)
        except EmailDeliveryError:
            logger.warning("google linked notice delivery failed")
        return result

    # New merchant: nothing is created until the store form is completed.
    profile = {
        "sub": subject,
        "email": email,
        "first_name": str(claims.get("given_name") or claims.get("name") or "").strip()[:100],
        "last_name": str(claims.get("family_name") or "").strip()[:100],
    }
    _set_cookie(response, SIGNUP_COOKIE, _seal(profile), SIGNUP_TTL_SECONDS)
    return {"status": "signup_required", "profile": {k: profile[k] for k in ("email", "first_name", "last_name")}}


@router.get("/google/pending")
def google_pending(request: Request):
    _require_enabled()
    profile = _open(request.cookies.get(SIGNUP_COOKIE), SIGNUP_TTL_SECONDS)
    if profile is None:
        raise HTTPException(status_code=404, detail="signup_expired")
    return {k: profile.get(k, "") for k in ("email", "first_name", "last_name")}


class GoogleCompleteRequest(BaseModel):
    first_name: str = Field(min_length=1, max_length=100)
    last_name: str = Field(min_length=1, max_length=100)
    organization_name: str = Field(min_length=2, max_length=255)
    country: str = Field(default="Algeria", min_length=2, max_length=100)
    wilaya: str | None = Field(default=None, max_length=100)
    city: str | None = Field(default=None, max_length=100)
    website_url: HttpUrl | None = None
    ecommerce_platform: str | None = Field(default=None, max_length=100)
    business_type: str | None = Field(default=None, max_length=100)
    primary_market: str | None = Field(default=None, max_length=100)
    phone: str | None = Field(default=None, max_length=32)
    monthly_orders: str | None = Field(default=None, max_length=64)

    @field_validator("first_name", "last_name", "organization_name", "country")
    @classmethod
    def reject_blank(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("This field must not be blank")
        return value


@router.post("/google/complete", status_code=201)
def google_complete(data: GoogleCompleteRequest, request: Request, response: Response, db: Session = Depends(get_db)):
    _require_enabled()
    _rate_limit(request, "register", 10)
    profile = _open(request.cookies.get(SIGNUP_COOKIE), SIGNUP_TTL_SECONDS)
    if profile is None or not profile.get("sub") or not profile.get("email"):
        raise HTTPException(status_code=400, detail="signup_expired")
    email, subject = profile["email"], profile["sub"]
    existing = db.scalar(select(User).where(User.email == email).with_for_update())
    squatted = _squatted_signup(db, existing) if existing is not None else None
    if existing is not None and squatted is None:
        raise HTTPException(status_code=409, detail="email_has_account")
    if db.scalar(select(OAuthIdentity.id).where(OAuthIdentity.provider == PROVIDER, OAuthIdentity.subject == subject)) is not None:
        raise HTTPException(status_code=409, detail="email_has_account")

    provisioning = OrdiumProvisioningClient()
    try:
        merchant_id = provisioning.provision_merchant(name=data.organization_name, email=email, business_type=data.business_type)
        provisioning.ensure_store(merchant_id)
        provisioning.activate_merchant(merchant_id)
        provisioning.ensure_store(merchant_id)
        (test_id, test_key), (live_id, live_key) = _create_dashboard_keys(provisioning, merchant_id)
    except OrdiumApiError as exc:
        raise HTTPException(status_code=503, detail="Unable to provision ORDIUM workspace") from exc

    now = datetime.now(timezone.utc)
    org_fields = dict(name=data.organization_name, merchant_id=merchant_id, country=data.country, wilaya=data.wilaya,
                      city=data.city, website_url=str(data.website_url) if data.website_url else None,
                      ecommerce_platform=data.ecommerce_platform, business_type=data.business_type,
                      primary_market=data.primary_market, phone=data.phone, monthly_orders=data.monthly_orders)
    if squatted is not None:
        # Take over the never-confirmed sign-up: its password and emailed links stop working.
        user = existing
        user.password_hash = hash_password(secrets.token_urlsafe(48))
        user.first_name, user.last_name = data.first_name, data.last_name
        user.status, user.email_verified_at = "active", now
        for token in db.scalars(select(EmailVerificationToken).where(
                EmailVerificationToken.user_id == user.id, EmailVerificationToken.used_at.is_(None))):
            token.used_at = now
        org = squatted.organization
        for field, value in org_fields.items():
            setattr(org, field, value)
        membership = squatted
        logger.info("google sign-up took over an unconfirmed sign-up user_id=%s", user.id)
    else:
        # Google verified the address. There is no password: an unguessable hash keeps the
        # password sign-in closed until the merchant sets one through password reset.
        user = User(email=email, password_hash=hash_password(secrets.token_urlsafe(48)), first_name=data.first_name,
                    last_name=data.last_name, status="active", email_verified_at=now)
        org = Organization(**org_fields)
        db.add_all([user, org])
        db.flush()
        membership = Membership(user_id=user.id, organization_id=org.id, role="owner")
        db.add(membership)
    db.add(OAuthIdentity(user_id=user.id, provider=PROVIDER, subject=subject, email=email, last_login_at=now))
    try:
        db.flush()
        session, raw = create_session(db, user, test_id, test_key, live_key)
        session.ordium_live_api_key_id = live_id
        _revoke_presented_session(db, request, keep_id=session.id)
        db.commit()
    except IntegrityError:
        # Two submissions of the same form raced: the other one created the account.
        db.rollback()
        logger.warning("google sign-up lost a race; provisioned merchant %s is unused", merchant_id)
        raise HTTPException(status_code=409, detail="email_has_account")
    set_session_cookie(response, raw)
    _clear_cookie(response, SIGNUP_COOKIE)
    db.refresh(membership)
    return session_response(db, user, membership)
