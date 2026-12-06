"""ordi admin CLI: lookups, confirmations, credits, plans, key revoke and audit."""
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest

from tests.admin_cleanup import admin_cleanup  # noqa: F401

from app.admin_cli import run
from app.db.database import SessionLocal
from app.models.api_key import ApiKey
from app.models.audit_log import AuditLog
from app.models.billing import BillingPayment, CreditLot
from app.models.enums import MerchantStatus
from app.models.merchant import Merchant
from app.services import usage_service

UTC = timezone.utc


@pytest.fixture
def db():
    session = SessionLocal()
    yield session
    session.close()


@pytest.fixture
def merchant(db):
    m = Merchant(name="Ordi Shop", email=f"ordi-{uuid4().hex[:8]}@example.com", status=MerchantStatus.ACTIVE)
    db.add(m)
    db.commit()
    return m


def call(db, *argv, answers=("yes",)):
    lines, queue = [], list(answers)
    code = run(list(argv), db, out=lines.append, ask=lambda _: queue.pop(0), actor="tester")
    return code, "\n".join(lines)


def admin_entries(db, m):
    return db.query(AuditLog).filter(AuditLog.resource_id == str(m.id), AuditLog.action.like("admin.%")).all()


def test_help_and_unknown(db):
    assert call(db)[0] == 0
    assert "ordi list" in call(db, "help")[1]
    assert call(db, "zz")[0] == 2


def test_lookup_by_prefix_and_email(db, merchant):
    for ref in (merchant.id.hex[:6], str(merchant.id)[:6], merchant.email.upper()):
        code, out = call(db, "show", ref)
        assert code == 0, out
        assert merchant.email in out
    assert call(db, "show", "zz")[0] == 1
    assert call(db, "show", "abc")[0] == 1  # too short


def test_ls_filters(db, merchant):
    code, out = call(db, "list", merchant.email[:12])
    assert code == 0 and merchant.email in out


def test_credit_add_needs_yes_and_reason(db, merchant):
    code, out = call(db, "credit", merchant.email, "50", answers=("", "gift", "no"))
    assert code == 1 and "nothing changed" in out
    db.expire_all()
    assert usage_service.credit_balance(db, merchant.id)["remaining"] == 0
    assert admin_entries(db, merchant) == []

    code, out = call(db, "credit", merchant.email, "50", "-r", "launch gift")
    assert code == 0, out
    db.expire_all()
    assert usage_service.credit_balance(db, merchant.id)["remaining"] == 50
    [entry] = admin_entries(db, merchant)
    assert entry.action == "admin.credits"
    assert entry.merchant_id is None  # hidden from the merchant's own audit log
    assert entry.metadata_json["by"] == "tester"
    assert entry.metadata_json["reason"] == "launch gift"
    assert entry.metadata_json["after"] == 50


def test_credit_remove_takes_manual_lots_first(db, merchant):
    now = datetime.now(UTC)
    pay = BillingPayment(merchant_id=merchant.id, kind="credits", product_code="credits_250", orders_granted=250,
                         amount_dzd=1000, status="paid", payment_method="edahabia")
    db.add(pay)
    db.flush()
    paid = CreditLot(merchant_id=merchant.id, payment_id=pay.id, quantity=250, remaining=250,
                     expires_at=now + timedelta(days=400))
    manual = CreditLot(merchant_id=merchant.id, quantity=30, remaining=30, expires_at=now + timedelta(days=100))
    db.add_all([paid, manual])
    db.commit()
    assert call(db, "credit", merchant.email, "-300", "-r", "x")[0] == 1  # more than the balance
    code, out = call(db, "credit", merchant.email, "-40", "-r", "mistake")
    assert code == 0, out
    db.expire_all()
    assert db.get(CreditLot, manual.id).remaining == 0
    assert db.get(CreditLot, paid.id).remaining == 240


def test_plan_give_extend_and_end(db, merchant):
    code, out = call(db, "plan", merchant.email, "pro", "2", "-r", "partner")
    assert code == 0, out
    db.expire_all()
    m = db.get(Merchant, merchant.id)
    assert m.plan_code == "pro" and m.monthly_order_limit == 3000
    first_expiry = usage_service._aware(m.plan_expires_at)
    assert first_expiry > datetime.now(UTC) + timedelta(days=55)

    code, out = call(db, "plan", merchant.email, "pro", "-r", "extend")
    assert code == 0 and "extend" in out
    db.expire_all()
    m = db.get(Merchant, merchant.id)
    assert usage_service._aware(m.plan_expires_at) == usage_service.add_months(first_expiry, 1)

    assert call(db, "plan", merchant.email, "gold", "-r", "x")[0] == 1
    code, out = call(db, "plan", merchant.email, "free", "-r", "ended deal")
    assert code == 0, out
    db.expire_all()
    m = db.get(Merchant, merchant.id)
    assert m.plan_code == "free" and m.monthly_order_limit == 20 and m.plan_expires_at is None
    assert len(admin_entries(db, merchant)) == 3


def test_revoke_key(db, merchant):
    key = ApiKey(merchant_id=merchant.id, name="shop", key_hash=uuid4().hex, environment="live", is_active=True)
    db.add(key)
    db.commit()
    code, out = call(db, "keys", merchant.email)
    assert code == 0 and key.id.hex[:8] in out
    code, out = call(db, "revoke", merchant.email, key.id.hex[:6], "-r", "leaked")
    assert code == 0, out
    db.expire_all()
    assert db.get(ApiKey, key.id).is_active is False
    assert call(db, "revoke", merchant.email, key.id.hex[:6], "-r", "again")[0] == 1
    code, out = call(db, "log", merchant.email)
    assert "key_revoked" in out and "leaked" in out


# ---- overview and extra reads ------------------------------------------------

def _order(db, m, env="live", **kw):
    from decimal import Decimal
    from app.models.order import Order
    order = Order(merchant_id=m.id, external_order_id=uuid4().hex[:10], environment=env,
                  total_amount=Decimal("2500"), first_name="Amine", last_name="B", **kw)
    db.add(order)
    db.commit()
    return order


def test_stats_and_health_run(db, merchant):
    _order(db, merchant)
    code, out = call(db, "stats")
    assert code == 0 and "Merchants" in out and "Revenue" in out
    code, out = call(db, "health")
    assert code == 0 and "Queues" in out and "last live order" in out


def test_orders_stores_payments(db, merchant):
    o = _order(db, merchant)
    code, out = call(db, "orders", merchant.email, "5")
    assert code == 0 and o.external_order_id in out and "2,500 DZD" in out
    assert call(db, "orders", merchant.email, "x")[0] == 1
    code, out = call(db, "stores", merchant.email)
    assert code == 0
    db.add(BillingPayment(merchant_id=merchant.id, kind="subscription", product_code="pro", interval="month",
                          orders_granted=3000, amount_dzd=6900, status="paid", payment_method="edahabia"))
    db.commit()
    code, out = call(db, "payments", merchant.email)
    assert code == 0 and "6,900 DZD" in out


def test_help_per_command(db):
    code, out = call(db, "help", "credit")
    assert code == 0 and "examples" in out and "ordi credit f054 500" in out
    code, out = call(db, "help")
    assert "ordi suspend" in out and "ordi user" in out


def test_suspend_blocks_api_keys_and_store_webhooks(db, merchant):
    from fastapi.testclient import TestClient
    from app.main import app
    from app.models.store import Store
    from app.models.store_integration import StoreIntegration
    from app.services.api_key_service import ApiKeyService

    client = TestClient(app)
    _key, raw = ApiKeyService(db).create_key(merchant, "k", "test", ["orders:write"])
    store = db.query(Store).filter(Store.merchant_id == merchant.id).first()
    integ = StoreIntegration(merchant_id=merchant.id, store_id=store.id, platform="custom",
                             external_store_id="x", display_name="shop", webhook_secret_encrypted="x")
    db.add(integ)
    db.commit()
    headers = {"Authorization": f"Bearer {raw}"}
    assert client.get("/api/v1/usage", headers=headers).status_code != 401

    code, out = call(db, "suspend", merchant.email, "-r", "fraud")
    assert code == 0, out
    assert client.get("/api/v1/usage", headers=headers).status_code == 401
    r = client.post(f"/api/v1/integrations/webhooks/custom/{integ.id}", content=b"{}")
    assert r.status_code == 403 and "suspended" in r.text
    assert call(db, "suspend", merchant.email, "-r", "again")[0] == 1

    code, out = call(db, "activate", merchant.email, "-r", "cleared")
    assert code == 0, out
    assert client.get("/api/v1/usage", headers=headers).status_code != 401
    assert client.post(f"/api/v1/integrations/webhooks/custom/{integ.id}", content=b"{}").status_code != 403
    actions = sorted(e.action for e in admin_entries(db, merchant))
    assert actions == ["admin.activate", "admin.suspend"]


def test_internal_admin_audit_endpoint(db):
    from fastapi.testclient import TestClient
    from app.core.config import settings
    from app.main import app

    client = TestClient(app)
    body = {"action": "user_disable", "resource_id": "u@example.com", "by": "ops", "reason": "spam",
            "details": {"before": "active"}}
    assert client.post("/internal/v1/admin/audit", json=body).status_code == 401
    r = client.post("/internal/v1/admin/audit", json=body,
                    headers={"X-ORDIUM-Internal-Key": settings.ordium_internal_shared_secret})
    assert r.status_code == 200, r.text
    entry = db.query(AuditLog).filter(AuditLog.resource_id == "u@example.com").one()
    assert entry.action == "admin.user_disable" and entry.metadata_json["reason"] == "spam"
    code, out = call(db, "log", "u@example.com")
    assert "user_disable" in out and "spam" in out
    bad = dict(body, action="Bad Action")
    assert client.post("/internal/v1/admin/audit", json=bad,
                       headers={"X-ORDIUM-Internal-Key": settings.ordium_internal_shared_secret}).status_code == 422


def test_record_hidden_command(db):
    from app.admin.cli import LOAD_ERRORS
    assert LOAD_ERRORS == {}
    assert "_record" not in call(db, "help")[1]
    assert call(db, "_record", "restart", "worker")[0] == 1  # needs -r
    code, out = call(db, "_record", "restart", "worker", "svc=worker", "-r", "stuck queue")
    assert code == 0, out
    entry = db.query(AuditLog).filter(AuditLog.action == "admin.restart").one()
    assert entry.resource_id == "worker" and entry.merchant_id is None
    assert entry.metadata_json["reason"] == "stuck queue" and entry.metadata_json["svc"] == "worker"
