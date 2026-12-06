import hashlib
import secrets
import base64
from cryptography.fernet import Fernet, MultiFernet
from datetime import datetime, timedelta, timezone
from fastapi import Depends, HTTPException, Request, Response, status
from sqlalchemy import select
from sqlalchemy.orm import Session
from app.core.config import settings
from app.db import get_db
from app.models.membership import Membership
from app.models.session import Session as DbSession
from app.models.user import User
from app.schemas.auth import SessionResponse
from app.core import permissions

COOKIE_NAME = "ordium_session"


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _derive_fernet(secret: str) -> Fernet:
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(secret.encode("utf-8")).digest()))


def _fernet() -> MultiFernet:
    """Encrypts the dashboard API keys stored on sessions.

    Rotation: put the new key in SESSION_ENCRYPTION_KEY and the old one in
    SESSION_ENCRYPTION_KEY_PREVIOUS; existing sessions keep decrypting. Sessions
    are short-lived, so once they have expired (or users re-login, which
    re-issues dashboard keys) the previous key can be dropped.
    """
    previous = [k.strip() for k in settings.session_encryption_key_previous.split(",") if k.strip()]
    keys = [settings.session_encryption_key, *[k for k in previous if k != settings.session_encryption_key]]
    return MultiFernet([_derive_fernet(k) for k in keys])

def _encrypt_dashboard_key(value: str | None) -> bytes | None:
    return _fernet().encrypt(value.encode("utf-8")) if value else None

def _decrypt_dashboard_key(value: bytes | None) -> str | None:
    return _fernet().decrypt(value).decode("utf-8") if value else None

def create_session(db: Session, user: User, ordium_api_key_id=None, dashboard_test_key: str | None = None, dashboard_live_key: str | None = None) -> tuple[DbSession, str]:
    raw = secrets.token_urlsafe(48)
    expires = datetime.now(timezone.utc) + timedelta(seconds=settings.session_ttl_seconds)
    session = DbSession(user_id=user.id, token_hash=_hash_token(raw), expires_at=expires, ordium_api_key_id=ordium_api_key_id, ordium_api_key_encrypted=_encrypt_dashboard_key(dashboard_test_key), ordium_live_api_key_encrypted=_encrypt_dashboard_key(dashboard_live_key))
    db.add(session)
    db.flush()
    return session, raw


def _as_utc(value: datetime) -> datetime:
    # Timestamps read from the database may come back timezone-naive depending on
    # the driver; normalize before any comparison with aware datetimes.
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


# Persist activity at most this often to avoid a database write on every dashboard request.
LAST_SEEN_WRITE_INTERVAL = timedelta(minutes=5)


def get_current_session(request: Request, db: Session = Depends(get_db)) -> tuple[DbSession, User, Membership]:
    raw = request.cookies.get(COOKIE_NAME)
    if not raw:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Authentication required")
    session = db.scalar(select(DbSession).where(DbSession.token_hash == _hash_token(raw), DbSession.revoked_at.is_(None)))
    now = datetime.now(timezone.utc)
    if session is None or _as_utc(session.expires_at) <= now:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Authentication required")
    user = db.get(User, session.user_id)
    if user is None or user.status != "active":
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Account is not active")
    membership = db.scalar(select(Membership).where(Membership.user_id == user.id).order_by(Membership.created_at.asc()))
    if membership is None:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Organization membership not found")

    changed = False
    if _as_utc(session.last_seen_at) <= now - LAST_SEEN_WRITE_INTERVAL:
        session.last_seen_at = now
        changed = True
    # Sliding expiry: an active merchant is not signed out mid-work after a fixed 24 hours.
    # Renew once less than half of the lifetime remains, capped by an absolute maximum from sign-in.
    ttl = timedelta(seconds=settings.session_ttl_seconds)
    absolute_end = _as_utc(session.created_at) + timedelta(seconds=settings.session_absolute_max_seconds)
    remaining = _as_utc(session.expires_at) - now
    if remaining < ttl / 2:
        renewed = min(now + ttl, absolute_end)
        if renewed > _as_utc(session.expires_at):
            session.expires_at = renewed
            session.last_seen_at = now
            changed = True
    if changed:
        db.commit()
    return session, user, membership


def set_session_cookie(response: Response, raw: str, max_age: int | None = None) -> None:
    # SameSite=Lax: every browser request reaches the account service through the Web origin's
    # same-origin proxy, so the cookie never needs to travel on cross-site requests (CSRF defence).
    # The cookie lives for the absolute session cap; the server-side expires_at (renewed while the
    # user is active) decides when the session really ends, so no cookie refresh is needed.
    response.set_cookie(
        COOKIE_NAME,
        raw,
        httponly=True,
        secure=settings.cookie_secure,
        samesite="lax",
        max_age=max_age if max_age is not None else settings.session_absolute_max_seconds,
        path="/",
    )


def clear_session_cookie(response: Response) -> None:
    response.delete_cookie(COOKIE_NAME, path="/", secure=settings.cookie_secure, httponly=True, samesite="lax")


def session_response(db: Session, user: User, membership: Membership) -> SessionResponse:
    org = membership.organization
    return SessionResponse(
        user={"id": user.id, "email": user.email, "first_name": user.first_name, "last_name": user.last_name, "status": user.status},
        organization={"id": org.id, "name": org.name, "merchant_id": org.merchant_id, "country": org.country, "wilaya": org.wilaya, "city": org.city, "website_url": org.website_url, "ecommerce_platform": org.ecommerce_platform, "business_type": org.business_type, "primary_market": org.primary_market, "phone": org.phone, "monthly_orders": org.monthly_orders},
        role=membership.role,
        permissions=sorted(permissions.effective(membership)),
    )
