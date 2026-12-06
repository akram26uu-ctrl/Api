"""ordi user commands (dashboard accounts), run inside the Control Plane container.

The host wrapper sends `user`, `team`, `logout`, `disable` and `enable` here; the
merchant commands run in the API container (app.admin_cli there). Writes ask for
a reason and a typed "yes", and are recorded in the API's audit log through the
internal endpoint before they are committed: no audit, no change.
"""
from __future__ import annotations

import os
import sys
from datetime import datetime, timedelta, timezone
from typing import Callable

from sqlalchemy import String, cast, func, select
from sqlalchemy.orm import Session

import app.models  # noqa: F401
from app.core.config import settings
from app.models.email_verification import EmailVerificationToken
from app.models.membership import Membership
from app.models.oauth_identity import OAuthIdentity
from app.models.organization import Organization
from app.models.session import Session as WebSession
from app.models.user import User
from app.services import email as email_service
from app.services.verification import VerificationService
from app.services.ordium_api import OrdiumApiError, OrdiumProvisioningClient

UTC = timezone.utc


class Abort(Exception):
    pass


def _aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def _stamp(value: datetime | None) -> str:
    return _aware(value).strftime("%Y-%m-%d %H:%M") if value else "-"


def _short(value) -> str:
    return str(value).replace("-", "")[:8] if value else "-"


def _c(on: bool, code: str, text) -> str:
    return f"\033[{code}m{text}\033[0m" if on else str(text)


def _smtp_configured() -> bool:
    return all((settings.smtp_host, settings.smtp_username, settings.smtp_password, settings.email_from))


class Users:
    def __init__(self, db: Session, out: Callable[[str], None] = print, ask: Callable[[str], str] = input,
                 actor: str = "unknown", color: bool = False, audit=None):
        self.db, self.out, self.ask, self.actor, self.color = db, out, ask, actor, color
        self.audit = audit or OrdiumProvisioningClient().record_admin_action

    def _status(self, value: str, width: int = 0) -> str:
        code = {"active": "32", "disabled": "31", "pending_verification": "33"}.get(value)
        return _c(self.color and bool(code), code or "0", f"{value:{width}}" if width else value)

    def _user(self, email: str) -> User:
        if "@" not in email:
            raise Abort("give the user's email")
        user = self.db.scalar(select(User).where(func.lower(User.email) == email.strip().lower()))
        if user is None:
            raise Abort(f"no dashboard user with email {email}")
        return user

    def _live_sessions(self, user: User) -> list[WebSession]:
        now = datetime.now(UTC)
        rows = self.db.scalars(select(WebSession).where(WebSession.user_id == user.id,
                                                        WebSession.revoked_at.is_(None))).all()
        return [s for s in rows if _aware(s.expires_at) > now]

    def _confirm(self, lines: list[str], reason: str | None) -> str:
        for line in lines:
            self.out(line)
        while not reason:
            reason = self.ask("reason: ").strip()
        if self.ask("type yes to apply: ").strip().lower() != "yes":
            raise Abort("cancelled, nothing changed")
        return reason

    def _record(self, action: str, user: User, reason: str, **details) -> None:
        try:
            self.audit(action=action, resource_id=user.email, by=self.actor, reason=reason,
                       ip=os.environ.get("ORDI_IP") or None, details=details)
        except OrdiumApiError:
            raise Abort("could not write the audit log (is the API up?) - nothing changed")

    def _end_sessions(self, user: User) -> int:
        from app.api.auth import _revoke_session_dashboard_keys
        sessions = self._live_sessions(user)
        now = datetime.now(UTC)
        for s in sessions:
            s.revoked_at = now
        self.db.flush()
        for s in sessions:
            _revoke_session_dashboard_keys(self.db, s)
        return len(sessions)

    # ---- reads -----------------------------------------------------------------
    def user(self, email: str) -> None:
        u = self._user(email)
        o = self.out
        o(_c(self.color, "1", f"{u.first_name} {u.last_name}  <{u.email}>"))
        o(f"  status    {self._status(u.status)}    verified {_stamp(u.email_verified_at)}    "
          f"created {_stamp(u.created_at)}")
        google = self.db.scalar(select(OAuthIdentity).where(OAuthIdentity.user_id == u.id))
        o(f"  google    {'linked, last ' + _stamp(google.last_login_at) if google else 'not linked'}")
        sessions = self._live_sessions(u)
        last = max((_aware(s.last_seen_at) for s in sessions), default=None)
        o(f"  sessions  {len(sessions)} signed in    last seen {_stamp(last)}")
        for m in self.db.scalars(select(Membership).where(Membership.user_id == u.id)).all():
            org = m.organization
            perms = "all" if m.role == "owner" or not m.permissions else ", ".join(m.permissions)
            o(f"  team      {org.name}  merchant {_short(org.merchant_id)}  role {m.role}  permissions {perms}")
            if org.phone or org.wilaya:
                o(f"            phone {org.phone or '-'}  wilaya {org.wilaya or '-'}  platform {org.ecommerce_platform or '-'}")

    def team(self, ref: str) -> None:
        ref = ref.strip()
        if "@" in ref:
            m = self.db.scalar(select(Membership).where(Membership.user_id == self._user(ref).id)
                               .order_by(Membership.created_at.asc()))
            orgs = [m.organization] if m else []
        else:
            key = ref.replace("-", "").lower()
            if len(key) < 4:
                raise Abort("give at least 4 characters of the merchant id, or an email")
            ids = func.replace(cast(Organization.merchant_id, String), "-", "")
            orgs = self.db.scalars(select(Organization).where(ids.like(f"{key}%")).limit(5)).all()
        if not orgs:
            raise Abort(f"no team found for {ref}")
        if len(orgs) > 1:
            raise Abort(f"{ref} matches several merchants - type more characters")
        org = orgs[0]
        self.out(_c(self.color, "1", f"{org.name}  merchant {_short(org.merchant_id)}"))
        rows = self.db.execute(select(Membership, User).join(User, User.id == Membership.user_id)
                               .where(Membership.organization_id == org.id)
                               .order_by(Membership.created_at.asc())).all()
        for m, u in rows:
            sessions = self._live_sessions(u)
            last = max((_aware(s.last_seen_at) for s in sessions), default=None)
            self.out(f"  {m.role:8} {self._status(u.status, 20)} {u.email:34} {u.first_name} {u.last_name}  "
                     f"{len(sessions)} sessions, last seen {_stamp(last)}")

    def sessions(self) -> None:
        now = datetime.now(UTC)
        rows = self.db.execute(select(WebSession, User).join(User, User.id == WebSession.user_id)
                               .where(WebSession.revoked_at.is_(None))).all()
        groups: dict = {}
        total = 0
        for s, u in rows:
            if _aware(s.expires_at) <= now:
                continue
            total += 1
            g = groups.setdefault(u.id, {"user": u, "count": 0, "last": None})
            g["count"] += 1
            seen = _aware(s.last_seen_at)
            if seen and (g["last"] is None or seen > g["last"]):
                g["last"] = seen
        floor = datetime.min.replace(tzinfo=UTC)
        ordered = sorted(groups.values(), key=lambda g: g["last"] or floor, reverse=True)
        for g in ordered[:20]:
            u = g["user"]
            m = self.db.scalar(select(Membership).where(Membership.user_id == u.id)
                               .order_by(Membership.created_at.asc()))
            org = m.organization.name if m else "-"
            self.out(f"  {u.email:34} {org:24} {g['count']:3} sessions  last seen {_stamp(g['last'])}")
        if len(ordered) > 20:
            self.out(f"  ... and {len(ordered) - 20} more users")
        self.out(_c(self.color, "1", f"{len(groups)} users signed in, {total} sessions"))

    def signups(self, days: str = "30") -> None:
        try:
            n = int(days)
        except ValueError:
            raise Abort("days must be a number between 1 and 365")
        if not 1 <= n <= 365:
            raise Abort("days must be a number between 1 and 365")
        since = datetime.now(UTC) - timedelta(days=n)
        users = [u for u in self.db.scalars(select(User).where(User.status == "pending_verification")
                                            .order_by(User.created_at.desc())).all()
                 if _aware(u.created_at) >= since]
        if not users:
            self.out(f"no pending sign-ups in the last {n} days")
            return
        self.out(f"pending sign-ups, last {n} days: {len(users)}")
        for u in users:
            m = self.db.scalar(select(Membership).where(Membership.user_id == u.id)
                               .order_by(Membership.created_at.asc()))
            org = m.organization.name if m else "-"
            tokens = self.db.scalars(select(EmailVerificationToken).where(EmailVerificationToken.user_id == u.id)).all()
            last = max((_aware(t.created_at) for t in tokens), default=None)
            self.out(f"  {u.email:34} created {_stamp(u.created_at)}  {org:24} "
                     f"{len(tokens)} links sent, last {_stamp(last)}")
        self.out("send a new link: ordi resend <email>")

    # ---- writes ----------------------------------------------------------------
    def logout(self, email: str, reason: str | None = None) -> None:
        u = self._user(email)
        count = len(self._live_sessions(u))
        if not count:
            raise Abort("this user is not signed in anywhere")
        reason = self._confirm([f"{u.email}: sign out of {count} session(s)"], reason)
        self._record("logout", u, reason, sessions=count)
        ended = self._end_sessions(u)
        self.db.commit()
        self.out(_c(self.color, "32", f"done: {ended} session(s) ended"))

    def disable(self, email: str, reason: str | None = None) -> None:
        u = self._user(email)
        if u.status == "disabled":
            raise Abort("this user is already disabled")
        owner = self.db.scalar(select(Membership).where(Membership.user_id == u.id, Membership.role == "owner"))
        lines = [f"{u.email}: disable (status {u.status} -> disabled) and sign out everywhere"]
        if owner is not None:
            lines.append(_c(self.color, "33", "  warning: this is a team owner - to block the whole merchant use: ordi suspend"))
        reason = self._confirm(lines, reason)
        before = u.status
        self._record("user_disable", u, reason, before=before)
        u.status = "disabled"
        ended = self._end_sessions(u)
        self.db.commit()
        self.out(_c(self.color, "32", f"done: {u.email} disabled, {ended} session(s) ended"))

    def enable(self, email: str, reason: str | None = None) -> None:
        u = self._user(email)
        if u.status != "disabled":
            raise Abort(f"this user is not disabled (status {u.status})")
        after = "active" if u.email_verified_at is not None else "pending_verification"
        reason = self._confirm([f"{u.email}: enable (status disabled -> {after})"], reason)
        self._record("user_enable", u, reason, after=after)
        u.status = after
        self.db.commit()
        self.out(_c(self.color, "32", f"done: {u.email} is {after}"))

    def resend(self, email: str, reason: str | None = None) -> None:
        u = self._user(email)
        if u.status != "pending_verification" or u.email_verified_at is not None:
            why = "disabled" if u.status == "disabled" else "already verified" if (
                u.email_verified_at is not None or u.status == "active") else f"status {u.status}"
            raise Abort(f"cannot resend: this user is {why}")
        if not _smtp_configured():
            raise Abort("SMTP not configured - nothing changed")
        reason = self._confirm([f"{u.email}: send a new verification link (older links stop working)"], reason)
        self._record("resend_verification", u, reason)
        now = datetime.now(UTC)
        self.db.query(EmailVerificationToken).filter(
            EmailVerificationToken.user_id == u.id,
            EmailVerificationToken.used_at.is_(None),
        ).update({EmailVerificationToken.used_at: now}, synchronize_session=False)
        token = VerificationService(self.db).create(u)
        try:
            email_service.send_verification_email(recipient=u.email, first_name=u.first_name, token=token)
        except email_service.EmailDeliveryError:
            self.db.rollback()
            raise Abort("email could not be sent - nothing changed")
        self.db.commit()
        self.out(_c(self.color, "32", f"done: new verification link sent to {u.email}"))


COMMANDS = {
    # name: (method, writes, min args, max args)
    "user": ("user", False, 1, 1),
    "team": ("team", False, 1, 1),
    "logout": ("logout", True, 1, 1),
    "disable": ("disable", True, 1, 1),
    "enable": ("enable", True, 1, 1),
    "resend": ("resend", True, 1, 1),
    "sessions": ("sessions", False, 0, 0),
    "signups": ("signups", False, 0, 1),
}


def run(argv: list[str], db: Session, out=print, ask=input, actor: str = "unknown", color: bool = False,
        audit=None) -> int:
    args = list(argv)
    reason = None
    if "-r" in args:
        i = args.index("-r")
        if i + 1 >= len(args):
            out("-r needs a reason")
            return 2
        reason = args[i + 1].strip()
        del args[i:i + 2]
    spec = COMMANDS.get(args[0]) if args else None
    if spec is None or not spec[2] <= len(args) - 1 <= spec[3]:
        out("usage: ordi user <email> | team <m> | logout <email> | disable <email> | enable <email> | "
            "resend <email> | sessions | signups [days]")
        return 2
    method, writes = spec[0], spec[1]
    kwargs = {"reason": reason} if writes else {}
    try:
        getattr(Users(db, out=out, ask=ask, actor=actor, color=color, audit=audit), method)(*args[1:], **kwargs)
    except Abort as exc:
        db.rollback()
        out(str(exc))
        return 1
    except (EOFError, KeyboardInterrupt):
        db.rollback()
        out("\ncancelled, nothing changed")
        return 1
    return 0


def main() -> int:
    from app.db import SessionLocal
    db = SessionLocal()
    try:
        return run(sys.argv[1:], db, actor=os.environ.get("ORDI_BY") or "unknown",
                   color=sys.stdout.isatty() and not os.environ.get("NO_COLOR"))
    finally:
        db.close()


if __name__ == "__main__":
    sys.exit(main())
