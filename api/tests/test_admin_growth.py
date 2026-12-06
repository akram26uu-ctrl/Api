"""ordi growth commands: expiring, funnel, inactive, near-limit, revenue, costs, export."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from uuid import uuid4

import pytest

from tests.admin_cleanup import admin_cleanup  # noqa: F401

from app.admin_cli import run
from app.db.database import SessionLocal
from app.models.billing import BillingPayment
from app.models.enums import MerchantStatus
from app.models.merchant import Merchant
from app.models.order import Order
from app.models.risk_model import AIReview
from app.models.whatsapp_message import WhatsAppMessage

UTC = timezone.utc


@pytest.fixture
def db():
    session = SessionLocal()
    yield session
    session.close()


def _merchant(db, **kw):
    m = Merchant(name="Growth Shop", email=f"growth-{uuid4().hex[:8]}@example.com",
                 status=kw.pop("status", MerchantStatus.ACTIVE), **kw)
    db.add(m)
    db.commit()
    return m


def call(db, *argv):
    lines = []
    code = run(list(argv), db, out=lines.append, ask=lambda _: "yes", actor="tester")
    return code, "\n".join(lines)


def _order(db, m, env="live", created=None):
    o = Order(merchant_id=m.id, external_order_id=uuid4().hex[:10], environment=env,
              total_amount=Decimal("2500"), first_name="A", last_name="B")
    if created:
        o.created_at = created
    db.add(o)
    db.commit()
    return o


def _pay(db, m, amount=2900, kind="subscription", live=True, paid_at=None, status="paid"):
    x = BillingPayment(merchant_id=m.id, kind=kind, product_code="starter" if kind == "subscription" else "credits_250",
                       interval="month" if kind == "subscription" else None, orders_granted=100,
                       amount_dzd=amount, status=status, payment_method="edahabia", livemode=live,
                       paid_at=paid_at or datetime.now(UTC))
    db.add(x)
    db.commit()
    return x


def test_arg_validation(db):
    for argv in (("expiring", "0"), ("expiring", "91"), ("expiring", "x"), ("funnel", "366"),
                 ("inactive", "0"), ("near-limit", "101"), ("revenue", "25"), ("costs", "400"),
                 ("costs", "zzzz-nobody@x.com"), ("export", "users")):
        assert call(db, *argv)[0] == 1, argv


def test_expiring(db):
    now = datetime.now(UTC)
    soon = _merchant(db, plan_code="starter", plan_expires_at=now + timedelta(days=3))
    far = _merchant(db, plan_code="pro", plan_expires_at=now + timedelta(days=60))
    gone = _merchant(db, plan_code="pro", plan_expires_at=now - timedelta(days=2))
    code, out = call(db, "expiring")
    assert code == 0
    assert soon.email in out and "in 2 days" in out or "in 3 days" in out
    assert far.email not in out
    assert "Ended recently" in out and gone.email in out
    assert far.email in call(db, "expiring", "90")[1]


def test_funnel(db):
    stuck = _merchant(db)
    full = _merchant(db)
    _order(db, full, "test")
    _order(db, full, "live")
    _pay(db, full)
    pending = _merchant(db, status=MerchantStatus.PENDING)
    # Newest first and capped at 10 per step: make ours the newest in the shared test DB.
    for m in (stuck, full, pending):
        m.created_at = datetime.now(UTC) + timedelta(minutes=1)
    db.commit()
    code, out = call(db, "funnel", "7")
    assert code == 0
    assert "created" in out and "paid (live)" in out and "paid (test)" in out
    assert stuck.email in out and pending.email in out
    assert full.email not in out


def test_inactive(db):
    old = _merchant(db)
    _order(db, old, created=datetime.now(UTC) - timedelta(days=40))
    never = _merchant(db)
    busy = _merchant(db)
    _order(db, busy)
    code, out = call(db, "inactive")
    assert code == 0
    assert old.email in out and never.email in out and busy.email not in out
    assert "never" in out


def test_near_limit(db):
    hot = _merchant(db, monthly_order_limit=5)
    for _ in range(5):
        _order(db, hot)
    cool = _merchant(db, monthly_order_limit=5)
    _order(db, cool)
    code, out = call(db, "near-limit")
    assert code == 0 and hot.email in out and "5/5" in out and cool.email not in out
    assert cool.email not in call(db, "near-limit", "100")[1]
    assert cool.email in call(db, "near-limit", "20")[1]


def test_revenue(db):
    m = _merchant(db, plan_code="starter", plan_interval="month",
                  plan_started_at=datetime.now(UTC), plan_expires_at=datetime.now(UTC) + timedelta(days=20))
    _pay(db, m, 2900)
    _pay(db, m, 1000, kind="credits")
    _pay(db, m, 777, live=False)
    code, out = call(db, "revenue", "2")
    assert code == 0
    assert datetime.now(UTC).strftime("%Y-%m") in out
    assert "MRR now" in out and "test-mode" in out
    assert call(db, "revenue")[0] == 0


def test_costs(db):
    m = _merchant(db)
    o = _order(db, m)
    db.add(WhatsAppMessage(order_id=o.id, merchant_id=m.id, environment="live", to_phone="0555000000",
                           template_name="t", template_language="ar", status="sent",
                           reply_token=uuid4().hex, sent_at=datetime.now(UTC)))
    db.add(AIReview(order_id=o.id, merchant_id=m.id, environment="live", mode="shadow", status="done",
                    prompt_tokens=900_000, completion_tokens=100_000))
    db.commit()
    _pay(db, m, 2900)
    code, out = call(db, "costs")
    assert code == 0 and m.email in out and "USD_TO_DZD = 135" in out
    code, out = call(db, "costs", m.email, "7")
    assert code == 0 and m.email in out
    assert "1000000" in out
    # (1 * 0.004 + 1.0 * 0.003) * 135 = 0.945 -> 1 DZD; paid 2,900 DZD
    assert "2,900 DZD" in out
    assert m.email in call(db, "costs", str(m.id)[:8], "30")[1]


def test_export(db):
    m = _merchant(db)
    _order(db, m)
    _pay(db, m, 2900)
    code, out = call(db, "export", "merchants")
    assert code == 0
    assert out.splitlines()[0] == "id,email,name,status,plan,plan_expires_at,created_at,live_orders_total"
    row = [l for l in out.splitlines() if m.email in l][0]
    assert row.endswith(",1") and "active" in row
    code, out = call(db, "export", "payments")
    assert code == 0
    assert out.splitlines()[0] == ("created_at,email,kind,product,interval,amount_dzd,status,method,"
                                   "livemode,paid_at")
    row = [l for l in out.splitlines() if m.email in l][0]
    assert ",subscription,starter,month,2900,paid,edahabia,true," in row
