"""Billing/quota alerts are emailed to the merchant once, with a branded receipt for payments."""
from datetime import datetime, timedelta, timezone

import pytest

from app.core.config import settings
from app.db.database import SessionLocal
from app.models.merchant import Merchant
from app.models.notification import Notification
from app.services.billing import service as billing_service
from app.services.email import merchant_emails
from scripts import send_merchant_emails
from tests.test_billing import SECRET, FakeChargily, _buy, _merchant, _pay

UTC = timezone.utc


@pytest.fixture(autouse=True)
def _settings(monkeypatch):
    monkeypatch.setattr(settings, "billing_enabled", True)
    monkeypatch.setattr(settings, "chargily_mode", "test")
    monkeypatch.setattr(settings, "chargily_secret_key", SECRET)
    monkeypatch.setattr(settings, "public_api_base_url", "https://api.ordium.test")
    monkeypatch.setattr(settings, "public_web_base_url", "https://www.ordium.dev")
    for key, value in (("smtp_host", "smtp.test"), ("smtp_username", "u"), ("smtp_password", "p"),
                       ("email_from", "ORDIUM <no-reply@ordium.dev>")):
        monkeypatch.setattr(settings, key, value)


@pytest.fixture
def outbox(monkeypatch):
    sent = []
    monkeypatch.setattr(merchant_emails, "_deliver", sent.append)
    return sent


@pytest.fixture
def fake_chargily(monkeypatch):
    FakeChargily.created = []
    FakeChargily.states = {}
    monkeypatch.setattr(billing_service, "ChargilyClient", FakeChargily)
    return FakeChargily


def _mine(outbox, email):
    return [m for m in outbox if m["To"] == email]


def _email_of(merchant_id):
    with SessionLocal() as db:
        return db.get(Merchant, merchant_id).email


def test_payment_receipt_is_emailed_once(fake_chargily, outbox):
    merchant_id, headers = _merchant()
    _buy(headers)
    assert _pay(fake_chargily.created[-1]["id"], 2900).status_code == 200
    send_merchant_emails.send_pending()
    send_merchant_emails.send_pending()  # second run sends nothing new
    mails = _mine(outbox, _email_of(merchant_id))
    assert len(mails) == 1
    html = mails[0].get_body(preferencelist=("html",)).get_content()
    text = mails[0].get_body(preferencelist=("plain",)).get_content()
    assert "2 900 دج" in html and "Starter" in html and "الذهبية" in html
    assert "https://www.ordium.dev/dashboard#/settings/usage" in html and "https://www.ordium.dev/dashboard#/settings/usage" in text
    assert any(p.get_content_type() == "image/png" for p in mails[0].walk())


def test_plan_ending_and_ended_come_from_the_sweep(outbox):
    now = datetime.now(UTC)
    ending_id, _ = _merchant(plan_code="starter", plan_interval="month", monthly_order_limit=1000,
                             plan_started_at=now - timedelta(days=28), plan_expires_at=now + timedelta(days=2))
    ended_id, _ = _merchant(plan_code="pro", plan_interval="month", monthly_order_limit=3000,
                            plan_started_at=now - timedelta(days=40), plan_expires_at=now - timedelta(hours=1))
    send_merchant_emails.sweep_plans()
    send_merchant_emails.sweep_plans()  # alerts de-duplicate
    send_merchant_emails.send_pending()
    ending = _mine(outbox, _email_of(ending_id))
    ended = _mine(outbox, _email_of(ended_id))
    assert len(ending) == 1 and "تنتهي قريبًا" in ending[0]["Subject"]
    assert len(ended) == 1 and "انتهت خطتك" in ended[0]["Subject"]


def test_test_mode_and_old_or_unemailed_kinds_are_skipped(outbox):
    merchant_id, _ = _merchant()
    with SessionLocal() as db:
        for env, kind, age in (("test", "usage.quota_reached", 0), ("live", "order.flagged", 0),
                               ("live", "usage.quota_reached", 10)):
            db.add(Notification(merchant_id=merchant_id, environment=env, notification_type=kind, title="t", message="m",
                                metadata_json={"limit": 20, "period_end": "2026-12-01"},
                                created_at=datetime.now(UTC) - timedelta(days=age)))
        db.commit()
    send_merchant_emails.send_pending()
    assert _mine(outbox, _email_of(merchant_id)) == []


def test_smtp_failure_keeps_the_alert_for_the_next_run(monkeypatch):
    merchant_id, _ = _merchant()
    with SessionLocal() as db:
        db.add(Notification(merchant_id=merchant_id, environment="live", notification_type="usage.credits_low",
                            title="t", message="m", metadata_json={"left": 7}))
        db.commit()

    def boom(message):
        raise merchant_emails.EmailDeliveryError("down")
    monkeypatch.setattr(merchant_emails, "_deliver", boom)
    send_merchant_emails.send_pending()
    sent = []
    monkeypatch.setattr(merchant_emails, "_deliver", sent.append)
    send_merchant_emails.send_pending()
    mine = [m for m in sent if m["To"] == _email_of(merchant_id)]
    assert len(mine) == 1 and "بقي 7 طلب" in mine[0].get_body(preferencelist=("html",)).get_content()


def test_every_kind_renders_and_escapes():
    for kind in merchant_emails.EMAIL_KINDS:
        email = merchant_emails.render(kind, {"plan": "<b>x</b>", "date": "2026-12-01", "used": 18, "limit": 20,
                                              "left": 3, "orders": 1000, "period_end": "<i>"})
        assert email is not None and "<b>x</b>" not in email.html and "<i>" not in email.html, kind
    assert merchant_emails.render("order.flagged", {}) is None
