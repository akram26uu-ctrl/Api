"""Team members: email invitations, per-member permissions, removal.

Managers (team.manage) can only grant permissions they hold themselves, never
touch the owner, and never edit or remove their own membership.
"""
from __future__ import annotations

import hashlib
import logging
import secrets
from datetime import datetime, timedelta, timezone
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, EmailStr, Field, field_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth import create_session, get_current_session, session_response, set_session_cookie
from app.core import permissions as perms
from app.core.config import settings
from app.db import get_db
from app.models.membership import Membership
from app.models.session import Session as DbSession
from app.models.team_invitation import TeamInvitation
from app.models.user import User
from app.schemas.auth import SessionResponse
from app.services.email import EmailDeliveryError, send_team_invitation_email
from app.services.ordium_api import OrdiumApiError, OrdiumProvisioningClient
from app.services.passwords import hash_password

router = APIRouter(prefix="/auth/team", tags=["Team"])
logger = logging.getLogger(__name__)

INVITATION_TTL_DAYS = 7
MAX_PENDING_INVITATIONS = 50


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _aware(value: datetime | None) -> datetime | None:
    if value is not None and value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _clean_line(value: str) -> str:
    return " ".join(value.split())[:120]


def _manager(session_data=Depends(get_current_session)):
    _session, user, membership = session_data
    if not perms.has(membership, perms.TEAM_MANAGE):
        raise HTTPException(status_code=403, detail="permission_denied:team.manage")
    return user, membership


def _grantable(manager: Membership, role: str, requested: list[str] | None) -> tuple[str, list[str]]:
    """(role label, permissions). A preset role sent with different permissions is stored as "custom",
    so the label never claims access the member does not have, or hides access they do."""
    if role not in perms.ASSIGNABLE_ROLES:
        raise HTTPException(status_code=422, detail="invalid_role")
    wanted = perms.normalize(perms.ROLE_PRESETS.get(role, ()) if role != "custom" and requested is None else requested)
    if not wanted:
        raise HTTPException(status_code=422, detail="no_permissions")
    beyond = set(wanted) - perms.effective(manager)
    if beyond:
        raise HTTPException(status_code=403, detail=f"cannot_grant:{sorted(beyond)[0]}")
    if role != "custom" and set(wanted) != set(perms.ROLE_PRESETS[role]):
        role = "custom"
    return role, wanted


def _invite_link(raw: str) -> str:
    return f"{settings.public_base_url.rstrip('/')}/accept-invite?token={raw}"


def _visible_link(raw: str) -> str | None:
    """The link proves the invitee owns the address, so it travels by email only.
    Test runs and opted-in local development may show it (same rule as verification tokens)."""
    env = settings.environment.strip().lower()
    if env == "test" or (env == "development" and settings.expose_verification_token):
        return _invite_link(raw)
    return None


def _status(inv: TeamInvitation) -> str:
    if inv.accepted_at:
        return "accepted"
    if inv.revoked_at:
        return "revoked"
    if _aware(inv.expires_at) <= _now():
        return "expired"
    return "pending"


def _serialize_invitation(inv: TeamInvitation) -> dict:
    inviter = inv.invited_by
    return {
        "id": str(inv.id), "email": inv.email, "role": inv.role, "permissions": perms.normalize(inv.permissions),
        "status": _status(inv), "expires_at": _aware(inv.expires_at), "created_at": _aware(inv.created_at),
        "invited_by": f"{inviter.first_name} {inviter.last_name}".strip() if inviter else None,
    }


def _serialize_member(m: Membership, me: User, last_seen: datetime | None) -> dict:
    u = m.user
    return {
        "id": str(m.id), "user_id": str(u.id), "email": u.email, "first_name": u.first_name, "last_name": u.last_name,
        "role": m.role, "permissions": sorted(perms.effective(m)), "is_owner": m.role == perms.OWNER,
        "is_you": u.id == me.id, "joined_at": _aware(m.created_at), "last_seen_at": _aware(last_seen),
    }


def _issue(db: Session, inv: TeamInvitation) -> str:
    raw = secrets.token_urlsafe(32)
    inv.token_hash = _hash(raw)
    inv.expires_at = _now() + timedelta(days=INVITATION_TTL_DAYS)
    return raw


def _send(inv: TeamInvitation, inviter: User, raw: str) -> bool:
    org = inv.organization
    try:
        return send_team_invitation_email(
            recipient=inv.email, organization_name=_clean_line(org.name),
            inviter_name=_clean_line(f"{inviter.first_name} {inviter.last_name}"),
            link=_invite_link(raw), expires_days=INVITATION_TTL_DAYS)
    except EmailDeliveryError:
        logger.warning("Team invitation email to %s could not be delivered", inv.id)
        return False


class InviteRequest(BaseModel):
    email: EmailStr
    role: Literal["admin", "confirmation", "shipping", "viewer", "custom"]
    permissions: list[str] | None = Field(default=None, max_length=20)


class MemberUpdate(BaseModel):
    role: Literal["admin", "confirmation", "shipping", "viewer", "custom"]
    permissions: list[str] | None = Field(default=None, max_length=20)


# ---- manager endpoints -------------------------------------------------------

@router.get("")
def list_team(session_data=Depends(get_current_session), db: Session = Depends(get_db)):
    _session, me, membership = session_data
    if not perms.has(membership, perms.TEAM_MANAGE):
        raise HTTPException(status_code=403, detail="permission_denied:team.manage")
    org_id = membership.organization_id
    members = db.scalars(select(Membership).where(Membership.organization_id == org_id).order_by(Membership.created_at)).all()
    seen = {}
    for m in members:
        seen[m.user_id] = db.scalar(select(DbSession.last_seen_at).where(DbSession.user_id == m.user_id)
                                    .order_by(DbSession.last_seen_at.desc()).limit(1))
    invitations = db.scalars(select(TeamInvitation).where(
        TeamInvitation.organization_id == org_id, TeamInvitation.accepted_at.is_(None), TeamInvitation.revoked_at.is_(None),
    ).order_by(TeamInvitation.created_at.desc())).all()
    return {
        "members": [_serialize_member(m, me, seen.get(m.user_id)) for m in members],
        "invitations": [_serialize_invitation(i) for i in invitations],
        "roles": {role: list(p) for role, p in perms.ROLE_PRESETS.items()},
        "permissions": list(perms.ALL_PERMISSIONS),
        "grantable": sorted(perms.effective(membership)),
    }


@router.post("/invitations", status_code=201)
def invite(data: InviteRequest, request: Request, manager=Depends(_manager), db: Session = Depends(get_db)):
    from app.api.auth import _rate_limit
    _rate_limit(request, "team-invite", 30)
    me, membership = manager
    email = str(data.email).strip().lower()
    role, granted = _grantable(membership, data.role, data.permissions)
    if db.scalar(select(User.id).where(User.email == email)) is not None:
        raise HTTPException(status_code=409, detail="email_has_account")
    pending = db.scalars(select(TeamInvitation).where(
        TeamInvitation.organization_id == membership.organization_id,
        TeamInvitation.accepted_at.is_(None), TeamInvitation.revoked_at.is_(None))).all()
    for old in pending:
        if old.email == email:
            old.revoked_at = _now()  # a new invitation replaces the previous one
    if len([p for p in pending if p.email != email and _status(p) == "pending"]) >= MAX_PENDING_INVITATIONS:
        raise HTTPException(status_code=429, detail="too_many_pending_invitations")
    inv = TeamInvitation(organization_id=membership.organization_id, email=email, role=role,
                         permissions=granted, invited_by_user_id=me.id, token_hash="", expires_at=_now())
    raw = _issue(db, inv)
    db.add(inv)
    db.flush()
    db.refresh(inv)
    link = _visible_link(raw)
    emailed = _send(inv, me, raw)
    if not emailed and link is None:
        db.rollback()
        raise HTTPException(status_code=503, detail="invitation_email_failed")
    db.commit()
    return {**_serialize_invitation(inv), "invite_url": link, "emailed": emailed}


def _own_invitation(db: Session, membership: Membership, invitation_id: UUID) -> TeamInvitation:
    inv = db.get(TeamInvitation, invitation_id)
    if inv is None or inv.organization_id != membership.organization_id or inv.accepted_at is not None:
        raise HTTPException(status_code=404, detail="Invitation not found")
    return inv


@router.post("/invitations/{invitation_id}/resend")
def resend(invitation_id: UUID, request: Request, manager=Depends(_manager), db: Session = Depends(get_db)):
    from app.api.auth import _rate_limit
    _rate_limit(request, "team-invite", 30)
    me, membership = manager
    inv = _own_invitation(db, membership, invitation_id)
    if inv.revoked_at is not None:
        raise HTTPException(status_code=409, detail="invitation_revoked")
    if set(perms.normalize(inv.permissions)) - perms.effective(membership):
        raise HTTPException(status_code=403, detail="cannot_grant")
    raw = _issue(db, inv)
    link = _visible_link(raw)
    emailed = _send(inv, me, raw)
    if not emailed and link is None:
        db.rollback()
        raise HTTPException(status_code=503, detail="invitation_email_failed")
    db.commit()
    return {**_serialize_invitation(inv), "invite_url": link, "emailed": emailed}


@router.delete("/invitations/{invitation_id}", status_code=204)
def revoke_invitation(invitation_id: UUID, manager=Depends(_manager), db: Session = Depends(get_db)):
    _me, membership = manager
    inv = _own_invitation(db, membership, invitation_id)
    inv.revoked_at = inv.revoked_at or _now()
    db.commit()
    return Response(status_code=204)


def _target(db: Session, manager: Membership, me: User, membership_id: UUID) -> Membership:
    target = db.get(Membership, membership_id)
    if target is None or target.organization_id != manager.organization_id:
        raise HTTPException(status_code=404, detail="Member not found")
    if target.role == perms.OWNER:
        raise HTTPException(status_code=403, detail="owner_is_protected")
    if target.user_id == me.id:
        raise HTTPException(status_code=403, detail="cannot_change_yourself")
    # A manager cannot act on someone holding permissions they lack.
    if perms.effective(target) - perms.effective(manager):
        raise HTTPException(status_code=403, detail="member_outranks_you")
    return target


@router.patch("/members/{membership_id}")
def update_member(membership_id: UUID, data: MemberUpdate, manager=Depends(_manager), db: Session = Depends(get_db)):
    me, membership = manager
    target = _target(db, membership, me, membership_id)
    target.role, target.permissions = _grantable(membership, data.role, data.permissions)
    db.commit()
    db.refresh(target)
    return _serialize_member(target, me, None)


@router.delete("/members/{membership_id}", status_code=204)
def remove_member(membership_id: UUID, manager=Depends(_manager), db: Session = Depends(get_db)):
    from app.api.auth import _revoke_session_dashboard_keys
    me, membership = manager
    target = _target(db, membership, me, membership_id)
    user = target.user
    merchant_id = membership.organization.merchant_id
    # Revoke the member's dashboard keys at the API, then delete the account
    # (sessions and membership cascade) so the email can be invited again.
    sessions = db.scalars(select(DbSession).where(DbSession.user_id == user.id)).all()
    key_ids = {k for s in sessions for k in (s.ordium_api_key_id, s.ordium_live_api_key_id) if k}
    if key_ids and merchant_id:
        provisioning = OrdiumProvisioningClient()
        for key_id in key_ids:
            try:
                provisioning.revoke_api_key(merchant_id, key_id)
            except Exception:
                logger.exception("Could not revoke dashboard key of removed member")
    for s in sessions:
        s.revoked_at = s.revoked_at or _now()
    db.flush()
    db.delete(user)
    db.commit()
    return Response(status_code=204)


# ---- invitee endpoints (public, token-authenticated) -------------------------

class TokenRequest(BaseModel):
    token: str = Field(min_length=32, max_length=256)


class AcceptRequest(TokenRequest):
    first_name: str = Field(min_length=1, max_length=100)
    last_name: str = Field(min_length=1, max_length=100)
    password: str = Field(min_length=12, max_length=128)

    @field_validator("first_name", "last_name")
    @classmethod
    def strip_names(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Required")
        return value

    @field_validator("password")
    @classmethod
    def password_strength(cls, value: str) -> str:
        if not any(c.isupper() for c in value) or not any(c.islower() for c in value) or not any(c.isdigit() for c in value):
            raise ValueError("Password must contain upper, lower, and numeric characters")
        return value


def _open_invitation(db: Session, raw: str, lock: bool = False) -> TeamInvitation:
    query = select(TeamInvitation).where(TeamInvitation.token_hash == _hash(raw.strip()))
    if lock:
        query = query.with_for_update()
    inv = db.scalar(query)
    if inv is None or _status(inv) != "pending":
        raise HTTPException(status_code=400, detail="invalid_or_expired_invitation")
    # An invitation is only as good as its inviter today: a manager who was removed or
    # downgraded must not keep a way back in through an invitation sent earlier.
    inviter = None if inv.invited_by_user_id is None else db.scalar(
        select(Membership).where(Membership.user_id == inv.invited_by_user_id,
                                 Membership.organization_id == inv.organization_id))
    if (inviter is None or not perms.has(inviter, perms.TEAM_MANAGE)
            or not set(perms.normalize(inv.permissions)) <= perms.effective(inviter)):
        raise HTTPException(status_code=400, detail="invalid_or_expired_invitation")
    return inv


@router.post("/invitations/lookup")
def lookup(data: TokenRequest, request: Request, db: Session = Depends(get_db)):
    from app.api.auth import _rate_limit
    _rate_limit(request, "team-accept", 30)
    inv = _open_invitation(db, data.token)
    inviter = inv.invited_by
    return {
        "email": inv.email, "organization_name": inv.organization.name, "role": inv.role,
        "permissions": perms.normalize(inv.permissions), "expires_at": _aware(inv.expires_at),
        "invited_by": f"{inviter.first_name} {inviter.last_name}".strip() if inviter else None,
    }


@router.post("/invitations/accept", response_model=SessionResponse)
def accept(data: AcceptRequest, request: Request, response: Response, db: Session = Depends(get_db)):
    from app.api.auth import _dashboard_keys_for_user, _rate_limit, _revoke_presented_session
    _rate_limit(request, "team-accept", 10)
    inv = _open_invitation(db, data.token, lock=True)
    if db.scalar(select(User.id).where(User.email == inv.email)) is not None:
        raise HTTPException(status_code=409, detail="email_has_account")
    merchant_id = inv.organization.merchant_id
    if merchant_id is None:
        raise HTTPException(status_code=409, detail="Organization provisioning is incomplete")
    now = _now()
    # Holding the emailed token proves the address: the account starts active and verified.
    user = User(email=inv.email, password_hash=hash_password(data.password), first_name=data.first_name,
                last_name=data.last_name, status="active", email_verified_at=now)
    db.add(user)
    db.flush()
    membership = Membership(user_id=user.id, organization_id=inv.organization_id, role=inv.role,
                            permissions=perms.normalize(inv.permissions), invited_by_user_id=inv.invited_by_user_id)
    db.add(membership)
    inv.accepted_at = now
    db.flush()
    try:
        (test_id, test_key), (live_id, live_key) = _dashboard_keys_for_user(db, user, OrdiumProvisioningClient(), merchant_id)
    except OrdiumApiError as exc:
        db.rollback()
        raise HTTPException(status_code=503, detail="Unable to create dashboard session") from exc
    session, raw = create_session(db, user, test_id, test_key, live_key)
    session.ordium_live_api_key_id = live_id
    _revoke_presented_session(db, request, keep_id=session.id)
    db.commit()
    set_session_cookie(response, raw)
    db.refresh(membership)
    return session_response(db, user, membership)
