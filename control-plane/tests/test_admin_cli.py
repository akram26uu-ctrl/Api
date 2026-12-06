"""ordi user commands in the Control Plane: lookups, disable/enable/logout, audit-first."""
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest

from app.admin_cli import run
from app.db import SessionLocal
from app.models.email_verification import EmailVerificationToken
from app.models.membership import Membership
from app.models.organization import Organization
from app.models.session import Session as WebSession
from app.models.user import User
from app.services.ordium_api import OrdiumApiError
from app.services.verification import VerificationService

UTC = timezone.utc


@pytest.fixture
def db():
    s = SessionLocal()
    yield s
    s.close()


@pytest.fixture
def account(db):
    merchant_id = uuid4()
    user = User(email=f"cp-{uuid4().hex[:8]}@example.com", password_hash="x", first_name="Sara",
                last_name="K", status="active", email_verified_at=datetime.now(UTC))
    org = Organization(name="Sara Shop", merchant_id=merchant_id)
    db.add_all([user, org])
    db.flush()
    db.add(Membership(user_id=user.id, organization_id=org.id, role="owner"))
    db.add(WebSession(user_id=user.id, token_hash=uuid4().hex, expires_at=datetime.now(UTC) + timedelta(days=1)))
    db.commit()
    return user, merchant_id


class Audit:
    def __init__(self, fail=False):
        self.calls, self.fail = [], fail

    def __call__(self, **kw):
        if self.fail:
            raise OrdiumApiError("down")
        self.calls.append(kw)


def call(db, *argv, audit=None, answers=("yes",)):
    lines, queue = [], list(answers)
    code = run(list(argv), db, out=lines.append, ask=lambda _: queue.pop(0), actor="tester", audit=audit or Audit())
    return code, "\n".join(lines)


def test_user_and_team(db, account):
    user, merchant_id = account
    code, out = call(db, "user", user.email.upper())
    assert code == 0 and "Sara Shop" in out and "1 signed in" in out
    for ref in (merchant_id.hex[:6], str(merchant_id)[:6], user.email):
        code, out = call(db, "team", ref)
        assert code == 0 and user.email in out and "owner" in out
    assert call(db, "user", "nobody@example.com")[0] == 1
    assert call(db, "team", "ab")[0] == 1


def test_disable_ends_sessions_and_blocks_old_links(db, account):
    user, _ = account
    token_raw = "raw-token-" + uuid4().hex
    db.add(EmailVerificationToken(user_id=user.id, token_hash=VerificationService(db)._hash(token_raw),
                                  expires_at=datetime.now(UTC) + timedelta(days=1)))
    db.commit()
    audit = Audit()
    code, out = call(db, "disable", user.email, "-r", "spam", audit=audit)
    assert code == 0, out
    assert "team owner" in out
    db.expire_all()
    assert db.get(User, user.id).status == "disabled"
    assert all(s.revoked_at for s in db.query(WebSession).filter(WebSession.user_id == user.id))
    assert audit.calls[0]["action"] == "user_disable" and audit.calls[0]["reason"] == "spam"
    assert VerificationService(db).consume(token_raw) is None
    assert db.get(User, user.id).status == "disabled"

    code, out = call(db, "enable", user.email, "-r", "ok")
    assert code == 0, out
    db.expire_all()
    assert db.get(User, user.id).status == "active"
    assert call(db, "enable", user.email, "-r", "again")[0] == 1


def test_logout_and_audit_failure_changes_nothing(db, account):
    user, _ = account
    code, out = call(db, "logout", user.email, "-r", "lost phone", audit=Audit(fail=True))
    assert code == 1 and "nothing changed" in out
    db.expire_all()
    assert db.query(WebSession).filter(WebSession.user_id == user.id, WebSession.revoked_at.is_(None)).count() == 1
    code, out = call(db, "logout", user.email, answers=("lost phone", "no"))
    assert code == 1
    code, out = call(db, "logout", user.email, "-r", "lost phone")
    assert code == 0 and "1 session" in out
    assert call(db, "logout", user.email, "-r", "again")[0] == 1


@pytest.fixture
def pending(db):
    user = User(email=f"pend-{uuid4().hex[:8]}@example.com", password_hash="x", first_name="Lina",
                last_name="B", status="pending_verification")
    org = Organization(name="Lina Shop", merchant_id=uuid4())
    db.add_all([user, org])
    db.flush()
    db.add(Membership(user_id=user.id, organization_id=org.id, role="owner"))
    old = VerificationService(db).create(user)
    db.commit()
    return user, old


@pytest.fixture
def sender(monkeypatch):
    sent = []
    monkeypatch.setattr("app.admin_cli._smtp_configured", lambda: True)
    monkeypatch.setattr("app.services.email.send_verification_email", lambda **kw: sent.append(kw))
    return sent


def _unused(db, user):
    return db.query(EmailVerificationToken).filter(EmailVerificationToken.user_id == user.id,
                                                   EmailVerificationToken.used_at.is_(None)).count()


def test_resend_happy_path(db, pending, sender):
    user, _ = pending
    audit = Audit()
    code, out = call(db, "resend", user.email, "-r", "asked", audit=audit)
    assert code == 0 and "older links stop working" in out
    assert len(sender) == 1 and sender[0]["recipient"] == user.email
    assert [c["action"] for c in audit.calls] == ["resend_verification"]
    db.expire_all()
    assert _unused(db, user) == 1
    assert db.query(EmailVerificationToken).filter_by(user_id=user.id).count() == 2


def test_resend_refused_for_active_and_disabled(db, account, pending, sender):
    active, _ = account
    code, out = call(db, "resend", active.email)
    assert code == 1 and "already verified" in out
    user, _ = pending
    user.status = "disabled"
    db.commit()
    code, out = call(db, "resend", user.email)
    assert code == 1 and "disabled" in out
    assert sender == []


def test_resend_audit_failure_changes_nothing(db, pending, sender):
    user, _ = pending
    code, out = call(db, "resend", user.email, "-r", "x", audit=Audit(fail=True))
    assert code == 1 and "nothing changed" in out
    assert sender == []
    db.expire_all()
    assert _unused(db, user) == 1
    assert db.query(EmailVerificationToken).filter_by(user_id=user.id).count() == 1


def test_resend_email_failure_rolls_back(db, pending, monkeypatch):
    from app.services.email import EmailDeliveryError
    user, _ = pending
    monkeypatch.setattr("app.admin_cli._smtp_configured", lambda: True)

    def boom(**kw):
        raise EmailDeliveryError("x")
    monkeypatch.setattr("app.services.email.send_verification_email", boom)
    code, out = call(db, "resend", user.email, "-r", "x")
    assert code == 1 and "email could not be sent" in out
    db.expire_all()
    assert db.query(EmailVerificationToken).filter_by(user_id=user.id).count() == 1
    assert _unused(db, user) == 1


def test_sessions_lists_user(db, account):
    user, _ = account
    code, out = call(db, "sessions")
    assert code == 0 and user.email in out and "Sara Shop" in out and "users signed in" in out


def test_signups(db, pending):
    user, _ = pending
    code, out = call(db, "signups")
    assert code == 0 and user.email in out and "Lina Shop" in out and "ordi resend <email>" in out
    assert call(db, "signups", "abc")[0] == 1
    assert call(db, "signups", "0")[0] == 1
    assert call(db, "signups", "7")[0] == 0
