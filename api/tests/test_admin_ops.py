"""ordi operations commands: queues, carriers, webhooks, emails and re-run actions."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from uuid import uuid4

import pytest

from tests.admin_cleanup import admin_cleanup  # noqa: F401

from app.admin import ops
from app.admin_cli import run
from app.core.config import settings
from app.db.database import SessionLocal
from app.models.api_key import ApiKey
from app.models.audit_log import AuditLog
from app.models.billing import BillingPayment
from app.models.carrier_account import CarrierAccount
from app.models.enums import MerchantStatus
from app.models.merchant import Merchant
from app.models.notification import Notification
from app.models.order import Order
from app.models.shipment import Shipment
from app.models.store import Store
from app.models.store_order_backlog import StoreOrderBacklog
from app.models.webhook_delivery import WebhookDelivery
from app.models.webhook_endpoint import WebhookEndpoint
from app.models.whatsapp_message import WhatsAppMessage
from app.services.billing.chargily import parse_checkout

UTC = timezone.utc


@pytest.fixture
def db():
    session = SessionLocal()
    yield session
    session.close()


def make_merchant(db, status=MerchantStatus.ACTIVE):
    m = Merchant(name="Ops Shop", email=f"ops-{uuid4().hex[:8]}@example.com", status=status)
    db.add(m)
    db.commit()
    return m


@pytest.fixture
def merchant(db):
    return make_merchant(db)


def call(db, *argv, answers=("yes",)):
    lines, queue = [], list(answers)
    code = run(list(argv), db, out=lines.append, ask=lambda _: queue.pop(0), actor="tester")
    return code, "\n".join(lines)


def audits(db, action):
    return db.query(AuditLog).filter(AuditLog.action == f"admin.{action}").all()


def make_store(db, m):
    store = Store(merchant_id=m.id, name="S", slug=f"s-{uuid4().hex[:8]}", is_active=True)
    db.add(store)
    db.commit()
    return store


def make_shipment(db, m, **kw):
    order = Order(merchant_id=m.id, external_order_id=uuid4().hex[:10], environment="live",
                  total_amount=Decimal("2500"), first_name="A", last_name="B")
    db.add(order)
    db.flush()
    sid = uuid4()
    fields = dict(id=sid, merchant_id=m.id, order_id=order.id, status="dispatch_failed", environment="live",
                  idempotency_key=str(sid), attempts=5, last_error="carrier said no", next_attempt_at=None)
    fields.update(kw)
    s = Shipment(**fields)
    db.add(s)
    db.commit()
    return s


# ---- read-only ----------------------------------------------------------------------

def test_shipments_sections(db, merchant):
    old = datetime.now(UTC) - timedelta(hours=3)
    failed = make_shipment(db, merchant)
    held = make_shipment(db, merchant, status="pending_dispatch", hold_reason="unconfirmed", last_error=None)
    stuck = make_shipment(db, merchant, status="pending_dispatch", created_at=old, last_error="slow")
    code, out = call(db, "shipments", merchant.email)
    assert code == 0, out
    assert "dispatch_failed" in out and "held" in out and "stuck" in out
    assert "unconfirmed: 1" in out and "carrier said no" in out
    for s in (failed, held, stuck):
        assert s.id.hex[:8] in out
    assert call(db, "shipments")[0] == 0


def test_backlog_list(db, merchant):
    store = make_store(db, merchant)
    db.add(StoreOrderBacklog(merchant_id=merchant.id, store_id=store.id, platform="shopify",
                             external_order_id="ORD-77", event_id="e1", reason="monthly_quota", attempts=2))
    db.commit()
    code, out = call(db, "backlog", merchant.email)
    assert code == 0 and "ORD-77" in out and "shopify" in out and "monthly_quota" in out


def test_whatsapp_report_masks_phones(db, merchant):
    order = Order(merchant_id=merchant.id, external_order_id=uuid4().hex[:10], environment="live",
                  total_amount=Decimal("100"), first_name="A", last_name="B")
    db.add(order)
    db.flush()
    db.add(WhatsAppMessage(order_id=order.id, merchant_id=merchant.id, environment="live", to_phone="0555123456",
                           template_name="t", template_language="ar", status="failed", reply_token=uuid4().hex,
                           last_error="template_rejected_xyz"))
    db.commit()
    code, out = call(db, "whatsapp", "2")
    assert code == 0, out
    assert "template_rejected_xyz" in out and "0555123456" not in out and "0555 ••" in out
    assert "sent" in out and "replied" in out
    assert call(db, "whatsapp", "99")[0] == 1


def test_emails_lists_due_unsent(db, merchant, monkeypatch):
    old = datetime.now(UTC) - timedelta(hours=2)
    due = Notification(merchant_id=merchant.id, environment="live", notification_type="billing.plan_ended",
                       title="t", message="m", created_at=old)
    fresh = Notification(merchant_id=merchant.id, environment="live", notification_type="usage.quota_warning",
                         title="t", message="m")
    sent = Notification(merchant_id=merchant.id, environment="live", notification_type="usage.quota_reached",
                        title="t", message="m", created_at=old, emailed_at=old)
    db.add_all([due, fresh, sent])
    db.commit()
    monkeypatch.setattr(ops.merchant_emails, "email_configured", lambda: False)
    code, out = call(db, "emails")
    assert code == 0, out
    assert "SMTP configured" in out and "no" in out
    assert merchant.email in out and "billing.plan_ended" in out
    assert out.count(merchant.email) == 1
    assert "usage.quota_reached" not in out


def test_carriers_list(db, merchant):
    store = make_store(db, merchant)
    db.add(CarrierAccount(merchant_id=merchant.id, store_id=store.id, environment="live", carrier_code="yalidine",
                          display_name="Main Yalidine", status="error", last_error="bad token"))
    db.commit()
    code, out = call(db, "carriers", merchant.email)
    assert code == 0 and "yalidine" in out and "bad token" in out and "error" in out


def make_endpoint(db, m, url="https://hooks.example.com/secret/path"):
    ep = WebhookEndpoint(merchant_id=m.id, environment="live", url=url, signing_secret_encrypted=b"x",
                         events=["order.created", "order.updated"], is_active=True)
    db.add(ep)
    db.commit()
    return ep


def make_delivery(db, ep, status="failed", error="HTTP 500", age_hours=1, attempts=8):
    d = WebhookDelivery(endpoint_id=ep.id, environment="live", event_id=uuid4(), event_type="order.created",
                        payload={}, status=status, attempts=attempts, last_error=error,
                        created_at=datetime.now(UTC) - timedelta(hours=age_hours))
    db.add(d)
    db.commit()
    return d


def test_webhooks_stats_hide_url_path(db, merchant):
    ep = make_endpoint(db, merchant)
    make_delivery(db, ep, "delivered", None)
    make_delivery(db, ep, "failed", "HTTP 503 boom")
    make_delivery(db, ep, "pending", None, attempts=0)
    code, out = call(db, "webhooks", merchant.email)
    assert code == 0, out
    assert "hooks.example.com" in out and "secret/path" not in out
    assert "delivered 1" in out and "failed 1" in out and "pending 1" in out and "HTTP 503 boom" in out
    assert "2 events" in out


def test_stale_keys(db, merchant):
    old = datetime.now(UTC) - timedelta(days=200)
    stale = ApiKey(merchant_id=merchant.id, name="oldkey", key_hash=uuid4().hex, environment="live",
                   is_active=True, created_at=old, last_used_at=old)
    never = ApiKey(merchant_id=merchant.id, name="neverkey", key_hash=uuid4().hex, environment="live",
                   is_active=True, created_at=old)
    fresh = ApiKey(merchant_id=merchant.id, name="freshkey", key_hash=uuid4().hex, environment="live",
                   is_active=True, last_used_at=datetime.now(UTC))
    system = ApiKey(merchant_id=merchant.id, name="syskey", key_hash=uuid4().hex, environment="live",
                    is_active=True, key_kind="system", created_at=old)
    db.add_all([stale, never, fresh, system])
    db.commit()
    code, out = call(db, "stale-keys")
    assert code == 0, out
    assert "oldkey" in out and "neverkey" in out and "never used" in out
    assert "freshkey" not in out and "syskey" not in out
    assert call(db, "stale-keys", "3")[0] == 1


# ---- writes ---------------------------------------------------------------------------

def test_retry_failed_shipment(db, merchant):
    s = make_shipment(db, merchant)
    code, out = call(db, "retry", s.id.hex[:8], answers=("because", "no"))
    assert code == 1 and "nothing changed" in out
    db.expire_all()
    assert db.get(Shipment, s.id).status == "dispatch_failed" and db.get(Shipment, s.id).attempts == 5

    code, out = call(db, "retry", s.id.hex[:8], "-r", "fixed")
    assert code == 0, out
    db.expire_all()
    s = db.get(Shipment, s.id)
    assert s.status == "pending_dispatch" and s.attempts == 0 and s.last_error is None
    assert s.next_attempt_at is not None
    assert audits(db, "shipment_retry")[-1].resource_type == "merchant"


def test_retry_never_lifts_merchant_decisions(db, merchant):
    for hold in ("review", "rejected", "awaiting_confirmation", "no_answer", "no_store"):
        s = make_shipment(db, merchant, status="pending_dispatch", hold_reason=hold, last_error=None)
        code, out = call(db, "retry", s.id.hex[:8], "--unhold", "-r", "x")
        assert code == 1 and "merchant's decision" in out
        db.expire_all()
        assert db.get(Shipment, s.id).hold_reason == hold
    held = make_shipment(db, merchant, status="pending_dispatch", hold_reason="out_of_stock", last_error=None)
    code, out = call(db, "retry", held.id.hex[:8], "-r", "x")
    assert code == 1 and "--unhold" in out
    assert call(db, "retry", make_shipment(db, merchant).id.hex[:8], "--unhold", "-r", "x")[0] == 1


def test_retry_unhold_and_refusals(db, merchant):
    s = make_shipment(db, merchant, status="pending_dispatch", hold_reason="out_of_stock", last_error=None)
    code, out = call(db, "retry", s.id.hex[:8], "--unhold", "-r", "stock arrived")
    assert code == 0, out
    db.expire_all()
    assert db.get(Shipment, s.id).hold_reason is None
    done = make_shipment(db, merchant, status="delivered")
    code, out = call(db, "retry", done.id.hex[:8], "-r", "x")
    assert code == 1 and "delivered" in out
    assert call(db, "retry", s.id.hex[:8], "--bogus", "-r", "x")[0] == 1


def test_backlog_retry(db, merchant):
    store = make_store(db, merchant)
    later = datetime.now(UTC) + timedelta(hours=5)
    row = StoreOrderBacklog(merchant_id=merchant.id, store_id=store.id, platform="shopify",
                            external_order_id="B-1", event_id="e", reason="monthly_quota", next_attempt_at=later)
    done = StoreOrderBacklog(merchant_id=merchant.id, store_id=store.id, platform="shopify",
                             external_order_id="B-2", event_id="e2", reason="r", next_attempt_at=later,
                             resolved_at=datetime.now(UTC))
    db.add_all([row, done])
    db.commit()
    code, out = call(db, "backlog-retry", merchant.email, answers=("why", "no"))
    assert code == 1
    db.expire_all()
    assert db.get(StoreOrderBacklog, row.id).next_attempt_at.replace(tzinfo=UTC) > datetime.now(UTC) + timedelta(hours=4)
    code, out = call(db, "backlog-retry", merchant.email, "-r", "quota raised")
    assert code == 0 and "1 backlog" in out
    db.expire_all()
    assert db.get(StoreOrderBacklog, row.id).next_attempt_at.replace(tzinfo=UTC) <= datetime.now(UTC)
    assert db.get(StoreOrderBacklog, done.id).next_attempt_at.replace(tzinfo=UTC) > datetime.now(UTC) + timedelta(hours=4)
    assert audits(db, "backlog_retry")
    # nothing unresolved is left that is not already due: still counts the one row, never the resolved one
    assert call(db, "backlog-retry", merchant.email, "-r", "again")[0] == 0


class FakeChargily:
    def __init__(self, status):
        self.status = status

    def retrieve_checkout(self, checkout_id):
        return parse_checkout({"id": checkout_id, "status": self.status, "amount": 2900, "currency": "dzd",
                               "livemode": False})


def test_paycheck(db, merchant, monkeypatch):
    monkeypatch.setattr(settings, "billing_enabled", True)
    monkeypatch.setattr(settings, "chargily_mode", "test")
    pending = BillingPayment(merchant_id=merchant.id, kind="credits", product_code="credits_250", orders_granted=250,
                             amount_dzd=2900, status="pending", payment_method="edahabia", livemode=False,
                             chargily_checkout_id=f"chk{uuid4().hex[:16]}")
    paid = BillingPayment(merchant_id=merchant.id, kind="credits", product_code="credits_250", orders_granted=250,
                          amount_dzd=2900, status="paid", payment_method="edahabia")
    db.add_all([pending, paid])
    db.commit()
    # already paid: reports and stops, no audit
    before = len(audits(db, "paycheck"))
    code, out = call(db, "paycheck", paid.id.hex[:8])
    assert code == 0 and "paid" in out and len(audits(db, "paycheck")) == before

    monkeypatch.setattr(ops, "_chargily_client", FakeChargily("paid"))
    code, out = call(db, "paycheck", pending.id.hex[:8], answers=("why", "no"))
    assert code == 1
    db.expire_all()
    assert db.get(BillingPayment, pending.id).status == "pending"
    code, out = call(db, "paycheck", pending.id.hex[:8], "-r", "webhook missed")
    assert code == 0 and "paid" in out, out
    db.expire_all()
    assert db.get(BillingPayment, pending.id).status == "paid"
    assert len(audits(db, "paycheck")) == before + 1
    monkeypatch.setattr(settings, "billing_enabled", False)
    other = BillingPayment(merchant_id=merchant.id, kind="credits", product_code="credits_250", orders_granted=250,
                           amount_dzd=1000, status="pending", payment_method="edahabia", chargily_checkout_id="co_x2")
    db.add(other)
    db.commit()
    code, out = call(db, "paycheck", other.id.hex[:8], "-r", "x")
    assert code == 1 and "billing is disabled" in out


def test_announce_active_only(db, merchant):
    suspended = make_merchant(db, MerchantStatus.SUSPENDED)
    code, out = call(db, "announce", "Maintenance", "Short pause tonight", answers=("why", "no"))
    assert code == 1
    assert db.query(Notification).filter(Notification.notification_type == "admin.announcement").count() == 0
    code, out = call(db, "announce", "Maintenance", "Short pause tonight", "warning", "-r", "planned")
    assert code == 0, out
    db.expire_all()
    mine = db.query(Notification).filter(Notification.merchant_id == merchant.id,
                                         Notification.notification_type == "admin.announcement").all()
    assert len(mine) == 1 and mine[0].severity == "warning" and mine[0].environment == "live"
    assert mine[0].resource_type == "announcement" and mine[0].title == "Maintenance"
    assert db.query(Notification).filter(Notification.merchant_id == suspended.id).count() == 0
    [entry] = audits(db, "announce")
    assert entry.resource_id == "all"
    # same resource id across recipients; a second announcement is not de-duplicated
    assert call(db, "announce", "Maintenance", "Short pause tonight", "-r", "again")[0] == 0
    db.expire_all()
    assert db.query(Notification).filter(Notification.merchant_id == merchant.id,
                                         Notification.notification_type == "admin.announcement").count() == 2


def _announced(db, m):
    return db.query(Notification).filter(Notification.merchant_id == m.id,
                                         Notification.notification_type == "admin.announcement").count()


def test_announce_to_some_merchants(db, merchant):
    other = make_merchant(db, MerchantStatus.ACTIVE)
    third = make_merchant(db, MerchantStatus.ACTIVE)
    code, out = call(db, "announce", "Hi", "Just you two", "--to", f"{merchant.id.hex[:8]},{other.email}",
                     "-r", "targeted")
    assert code == 0, out
    assert "2 merchant(s)" in out and merchant.email in out and other.email in out
    db.expire_all()
    assert _announced(db, merchant) == 1 and _announced(db, other) == 1 and _announced(db, third) == 0
    assert audits(db, "announce")[-1].resource_id.startswith("to:")

    suspended = make_merchant(db, MerchantStatus.SUSPENDED)
    code, out = call(db, "announce", "Hi", "x", "--to", suspended.email, "-r", "r")
    assert code == 1 and "not active" in out
    assert call(db, "announce", "Hi", "x", "--to", merchant.email, "--plan", "pro", "-r", "r")[0] == 1
    assert call(db, "announce", "Hi", "x", "--to", "-r", "r")[0] in (1, 2)


def test_announce_by_plan_expiring_inactive(db, merchant):
    from datetime import datetime as _dt
    pro = make_merchant(db, MerchantStatus.ACTIVE)
    pro.plan_code, pro.monthly_order_limit = "pro", 3000
    pro.plan_started_at = _dt.now(UTC) - timedelta(days=25)
    pro.plan_expires_at = _dt.now(UTC) + timedelta(days=3)
    db.commit()
    code, out = call(db, "announce", "Pro", "For pro", "--plan", "pro", "-r", "r")
    assert code == 0 and pro.email in out and merchant.email not in out, out
    code, out = call(db, "announce", "Renew", "Ends soon", "warning", "--expiring", "7", "-r", "r")
    assert code == 0 and pro.email in out, out
    db.expire_all()
    assert db.query(Notification).filter(Notification.merchant_id == pro.id,
                                         Notification.title == "Renew").one().severity == "warning"
    code, out = call(db, "announce", "Miss you", "Come back", "--inactive", "14", "-r", "r")
    assert code == 0 and merchant.email in out or "more" in out, out
    assert call(db, "announce", "x", "y", "--plan", "gold", "-r", "r")[0] == 1
    assert call(db, "announce", "x", "y", "--expiring", "500", "-r", "r")[0] == 1


def test_announce_validation(db, merchant):
    assert call(db, "announce", "x" * 121, "m", "-r", "r")[0] == 1
    assert call(db, "announce", "t", "m" * 1001, "-r", "r")[0] == 1
    assert call(db, "announce", "t", "m", "urgent", "-r", "r")[0] == 1


def test_replay_failed_deliveries(db, merchant):
    ep = make_endpoint(db, merchant)
    failed = make_delivery(db, ep, "failed", "HTTP 500", age_hours=2)
    old = make_delivery(db, ep, "failed", "HTTP 500", age_hours=100)
    ok = make_delivery(db, ep, "delivered", None, attempts=1)
    code, out = call(db, "replay", merchant.email, answers=("why", "no"))
    assert code == 1
    db.expire_all()
    assert db.get(WebhookDelivery, failed.id).status == "failed"
    code, out = call(db, "replay", merchant.email, "-r", "customer endpoint fixed")
    assert code == 0 and "1 delivery" in out, out
    db.expire_all()
    d = db.get(WebhookDelivery, failed.id)
    assert d.status == "pending" and d.attempts == 0 and d.next_attempt_at is not None and d.last_error is None
    assert db.get(WebhookDelivery, old.id).status == "failed"
    assert db.get(WebhookDelivery, ok.id).status == "delivered"
    assert audits(db, "webhook_replay")
    assert call(db, "replay", merchant.email, "0", "-r", "x")[0] == 1
