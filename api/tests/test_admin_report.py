"""ordi report / alerts and the ops-watch cycle (alert emails once on start and once on clear)."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from uuid import uuid4

import pytest

from tests.admin_cleanup import admin_cleanup  # noqa: F401

from app.admin import report as rep
from app.admin_cli import run
from app.db.database import SessionLocal
from app.models.enums import MerchantStatus
from app.models.merchant import Merchant
from app.models.ops_alert import OpsAlertState
from app.models.order import Order
from app.models.shipment import Shipment

UTC = timezone.utc


@pytest.fixture
def db():
    s = SessionLocal()
    s.query(OpsAlertState).delete()
    s.query(Shipment).filter(Shipment.status == "dispatch_failed").delete()
    s.commit()
    yield s
    s.rollback()
    s.query(OpsAlertState).delete()
    s.commit()
    s.close()


def _failed_shipment(db):
    m = Merchant(name="Rep", email=f"rep-{uuid4().hex[:8]}@example.com", status=MerchantStatus.ACTIVE)
    db.add(m)
    db.flush()
    o = Order(merchant_id=m.id, external_order_id=uuid4().hex[:10], environment="live",
              total_amount=Decimal("100"), first_name="A", last_name="B")
    db.add(o)
    db.flush()
    sid = uuid4()
    s = Shipment(id=sid, merchant_id=m.id, order_id=o.id, environment="live", status="dispatch_failed",
                 idempotency_key=str(sid))
    db.add(s)
    db.commit()
    return s


class Mail:
    def __init__(self, ok=True, fail=False):
        self.sent, self.ok, self.fail = [], ok, fail

    def __call__(self, subject, body):
        if self.fail:
            raise OSError("smtp down")
        self.sent.append((subject, body))
        return self.ok


def _disk(monkeypatch, used):
    monkeypatch.setattr(rep.shutil, "disk_usage",
                        lambda p: type("U", (), {"used": used, "total": 100, "free": 100 - used})())


def test_alert_waits_grace_then_emails_once_then_resolves(db, monkeypatch):
    _disk(monkeypatch, 10)
    shipment = _failed_shipment(db)
    t0 = datetime.now(UTC)
    mail = Mail()
    r = rep.run_once(db, t0, send=mail, http=False)  # first sighting: pending only
    assert r["started"] == [] and mail.sent == []
    r = rep.run_once(db, t0 + timedelta(minutes=5), send=mail, http=False)
    assert "shipments_failed" in r["started"] and r["emailed"]
    assert len(mail.sent) == 1 and "failed to dispatch" in mail.sent[0][1]
    r = rep.run_once(db, t0 + timedelta(minutes=10), send=mail, http=False)  # still active: no new email
    assert r["started"] == [] and len(mail.sent) == 1

    db.delete(db.get(Shipment, shipment.id))
    db.commit()
    r = rep.run_once(db, t0 + timedelta(minutes=15), send=mail, http=False)
    assert r["cleared"] == ["shipments_failed"] and "resolved" in mail.sent[-1][0]
    assert db.get(OpsAlertState, "shipments_failed").active is False


def test_blip_shorter_than_grace_sends_nothing(db, monkeypatch):
    t0 = datetime.now(UTC)
    mail = Mail()
    _disk(monkeypatch, 95)
    rep.run_once(db, t0, send=mail, http=False)
    _disk(monkeypatch, 10)
    rep.run_once(db, t0 + timedelta(minutes=5), send=mail, http=False)
    _disk(monkeypatch, 95)
    r = rep.run_once(db, t0 + timedelta(minutes=10), send=mail, http=False)
    assert r["started"] == [] and mail.sent == []


def test_failed_email_is_retried_but_never_duplicated(db, monkeypatch):
    _disk(monkeypatch, 95)
    t0 = datetime.now(UTC)
    rep.run_once(db, t0, send=Mail(), http=False)
    r = rep.run_once(db, t0 + timedelta(minutes=5), send=Mail(fail=True), http=False)
    assert r.get("error") and db.get(OpsAlertState, "disk_full").active is True
    mail = Mail()
    rep.run_once(db, t0 + timedelta(minutes=10), send=mail, http=False)
    assert len(mail.sent) == 1 and "CRITICAL" in mail.sent[0][0]
    rep.run_once(db, t0 + timedelta(minutes=15), send=mail, http=False)
    assert len(mail.sent) == 1


def test_daily_report_once_per_day(db, monkeypatch):
    _disk(monkeypatch, 10)
    now = datetime(2026, 12, 1, 7, 5, tzinfo=UTC)  # 08:05 in Algiers
    mail = Mail()
    monkeypatch.delenv("OPS_REPORT_HOUR", raising=False)
    assert rep.run_once(db, now, send=mail, http=False)["daily"] is False
    monkeypatch.setenv("OPS_REPORT_HOUR", "8")
    assert rep.run_once(db, now, send=mail, http=False)["daily"] is True
    assert "daily report" in mail.sent[-1][0] and "Merchants" in mail.sent[-1][1]
    assert rep.run_once(db, now + timedelta(minutes=5), send=mail, http=False)["daily"] is False


def test_report_and_alerts_commands(db, monkeypatch):
    monkeypatch.setattr(rep, "_http_ok", lambda url: True)
    monkeypatch.delenv("OPS_ALERT_EMAIL", raising=False)
    lines = []
    assert run(["report"], db, out=lines.append) == 0
    text = "\n".join(lines)
    assert "Merchants" in text and "Queues" in text and "Alerts" in text
    lines = []
    assert run(["report", "--email"], db, out=lines.append) == 0
    assert "OPS_ALERT_EMAIL is not set" in "\n".join(lines)
    assert run(["report", "--bad"], db, out=lines.append) == 1
    lines = []
    assert run(["alerts"], db, out=lines.append) == 0
    assert "Tracked by ops-watch" in "\n".join(lines)
