"""Billing: plan quota + prepaid credits, Chargily checkout and signed webhooks."""
import hashlib
import hmac
import json
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient

from app.core.config import settings
from app.db.database import SessionLocal
from app.main import app
from app.models.billing import BillingPayment, CreditLot
from app.models.enums import MerchantStatus
from app.models.merchant import Merchant
from app.models.notification import Notification
from app.models.store import Store
from app.services import usage_service
from app.services.api_key_service import ApiKeyService
from app.services.billing import service as billing_service
from app.services.billing.chargily import ChargilyClient, normalize_checkout_url, verify_signature

client = TestClient(app)
SECRET = "test_sk_pytest_billing_secret"
UTC = timezone.utc


@pytest.fixture(autouse=True)
def _billing_settings(monkeypatch):
    monkeypatch.setattr(settings, "billing_enabled", True)
    monkeypatch.setattr(settings, "chargily_mode", "test")
    monkeypatch.setattr(settings, "chargily_secret_key", SECRET)
    monkeypatch.setattr(settings, "public_api_base_url", "https://api.ordium.test")
    monkeypatch.setattr(settings, "public_web_base_url", "https://app.ordium.test")


class FakeChargily:
    """Stands in for Chargily: records create calls and answers retrieve from a dict."""
    created: list[dict] = []
    states: dict[str, dict] = {}

    def __init__(self, *args, **kwargs):
        pass

    def create_checkout(self, **body):
        checkout_id = f"01chk{uuid4().hex[:20]}"
        FakeChargily.created.append({"id": checkout_id, **body})
        from app.services.billing.chargily import parse_checkout
        data = {"id": checkout_id, "status": "pending", "amount": body["amount"], "currency": "dzd",
                "livemode": False, "checkout_url": f"https://pay.chargily.dz/test/checkouts/{checkout_id}/pay"}
        FakeChargily.states[checkout_id] = data
        return parse_checkout(data)

    def retrieve_checkout(self, checkout_id):
        from app.services.billing.chargily import parse_checkout
        return parse_checkout(FakeChargily.states[checkout_id])


@pytest.fixture
def fake_chargily(monkeypatch):
    FakeChargily.created = []
    FakeChargily.states = {}
    monkeypatch.setattr(billing_service, "ChargilyClient", FakeChargily)
    return FakeChargily


def _merchant(environment="live", **fields):
    with SessionLocal() as db:
        merchant = Merchant(name="B", email=f"b-{uuid4()}@ordium.local", status=MerchantStatus.ACTIVE,
                            **fields)
        db.add(merchant)
        db.flush()
        store = Store(merchant_id=merchant.id, name="S", slug=f"b-{uuid4().hex[:8]}", is_active=True)
        db.add(store)
        db.flush()
        _, raw = ApiKeyService(db).create_key(
            merchant, "dash", environment, ["metrics:read", "keys:manage"], store_id=store.id)
        db.commit()
        return merchant.id, {"Authorization": f"Bearer {raw}"}


def _signed(event: dict) -> tuple[bytes, dict]:
    raw = json.dumps(event).encode()
    signature = hmac.new(SECRET.encode(), raw, hashlib.sha256).hexdigest()
    return raw, {"signature": signature, "Content-Type": "application/json"}


def _event(checkout_id, status="paid", amount=2900, livemode="false", event_type=None):
    return {
        "id": f"evt_{uuid4().hex[:10]}", "entity": "event", "livemode": livemode,
        "type": event_type or f"checkout.{status}",
        "data": {"id": checkout_id, "entity": "checkout", "status": status, "amount": amount,
                 "currency": "dzd", "livemode": livemode == "true", "fees": 37, "metadata": [{"k": "v"}]},
    }


def _buy(headers, **body):
    payload = {"kind": "subscription", "code": "starter", "interval": "month", "payment_method": "edahabia",
               "locale": "ar", **body}
    return client.post("/api/v1/billing/checkout", headers=headers, json=payload)


def _pay(checkout_id, amount, status="paid"):
    raw, headers = _signed(_event(checkout_id, status=status, amount=amount))
    return client.post("/api/v1/billing/chargily/webhook", content=raw, headers=headers)


# ---- quota arithmetic -------------------------------------------------------

def test_add_months_clamps_to_month_end():
    assert usage_service.add_months(datetime(2026, 1, 31, tzinfo=UTC), 1) == datetime(2026, 2, 28, tzinfo=UTC)
    assert usage_service.add_months(datetime(2026, 11, 15, tzinfo=UTC), 2) == datetime(2027, 1, 15, tzinfo=UTC)
    assert usage_service.add_months(datetime(2026, 3, 10, tzinfo=UTC), 12) == datetime(2027, 3, 10, tzinfo=UTC)


def test_paid_plan_periods_follow_the_start_day():
    merchant = Merchant(plan_code="pro", plan_started_at=datetime(2026, 1, 20, 9, tzinfo=UTC),
                        plan_expires_at=datetime(2027, 1, 20, 9, tzinfo=UTC), monthly_order_limit=3000)
    start, end = usage_service.period_bounds(merchant, datetime(2026, 3, 5, tzinfo=UTC))
    assert (start, end) == (datetime(2026, 2, 20, 9, tzinfo=UTC), datetime(2026, 3, 20, 9, tzinfo=UTC))
    free = Merchant(plan_code="free", monthly_order_limit=100)
    assert usage_service.period_bounds(free, datetime(2026, 3, 5, tzinfo=UTC))[0] == datetime(2026, 3, 1, tzinfo=UTC)


def _add_lot(db, merchant_id, remaining, days=30, quantity=None):
    lot = CreditLot(merchant_id=merchant_id, quantity=quantity or remaining, remaining=remaining,
                    expires_at=datetime.now(UTC) + timedelta(days=days))
    db.add(lot)
    db.flush()
    return lot


def test_credits_are_spent_only_after_the_plan_quota(monkeypatch):
    merchant_id, _ = _merchant(monthly_order_limit=2)
    used = {"n": 0}
    monkeypatch.setattr(usage_service, "_orders_used", lambda db, mid, start: used["n"])
    with SessionLocal() as db:
        later = _add_lot(db, merchant_id, 5, days=200)
        sooner = _add_lot(db, merchant_id, 1, days=10)
        expired = _add_lot(db, merchant_id, 50, days=-1)
        db.commit()

        usage = usage_service.enforce_live_quota(db, merchant_id)
        assert "credit_spent" not in usage
        used["n"] = 2
        assert usage_service.enforce_live_quota(db, merchant_id)["credit_spent"]
        db.refresh(sooner)
        assert sooner.remaining == 0  # oldest-expiring lot first
        usage_service.enforce_live_quota(db, merchant_id)
        db.refresh(later)
        db.refresh(expired)
        assert later.remaining == 4 and expired.remaining == 50
        assert usage_service.live_quota_exhausted(db, merchant_id) is False
        db.commit()


def test_no_quota_and_no_credits_refuses(monkeypatch):
    merchant_id, _ = _merchant(monthly_order_limit=1)
    monkeypatch.setattr(usage_service, "_orders_used", lambda db, mid, start: 1)
    with SessionLocal() as db:
        _add_lot(db, merchant_id, 3, days=-5)  # expired credits do not count
        db.commit()
        assert usage_service.live_quota_exhausted(db, merchant_id) is True
        with pytest.raises(ValueError, match="usage_quota_exceeded"):
            usage_service.enforce_live_quota(db, merchant_id)


def test_last_credit_alerts(monkeypatch):
    merchant_id, _ = _merchant(monthly_order_limit=0)
    monkeypatch.setattr(usage_service, "_orders_used", lambda db, mid, start: 0)
    with SessionLocal() as db:
        _add_lot(db, merchant_id, 1, quantity=250)
        db.commit()
        usage_service.enforce_live_quota(db, merchant_id)
        db.commit()
        kinds = {n.notification_type for n in db.query(Notification).filter(Notification.merchant_id == merchant_id)}
    assert "usage.credits_exhausted" in kinds


def test_ended_plan_falls_back_to_free():
    past = datetime.now(UTC) - timedelta(days=1)
    merchant_id, headers = _merchant(plan_code="pro", monthly_order_limit=3000, plan_interval="month",
                                     plan_started_at=past - timedelta(days=30), plan_expires_at=past)
    body = client.get("/api/v1/billing/catalog", headers=headers).json()
    assert body["usage"]["plan_code"] == "free" and body["usage"]["evaluations_limit"] == 20
    assert body["free_plan"]["limits"] == {"max_stores": 1, "max_connections": 1, "shipping": False}
    with SessionLocal() as db:
        kinds = {n.notification_type for n in db.query(Notification).filter(Notification.merchant_id == merchant_id)}
    assert "billing.plan_ended" in kinds


def test_annual_prices_carry_the_discount():
    from app.core.billing_plans import PAID_PLANS
    assert {code: plan.price_for("year") for code, plan in PAID_PLANS.items()} == {
        "starter": 27_800, "pro": 66_200, "business": 203_000}


# ---- checkout ---------------------------------------------------------------

def test_checkout_url_is_upgraded_to_https():
    # Chargily hands back an http:// page that 301-redirects to https; the dashboard
    # only follows https links, so the stored/returned URL must already be https.
    assert normalize_checkout_url(
        "http://pay.chargily.dz/checkouts/chk_1/pay") == "https://pay.chargily.dz/checkouts/chk_1/pay"
    assert normalize_checkout_url(
        "http://pay.chargily.dz/test/checkouts/chk_1/pay") == "https://pay.chargily.dz/test/checkouts/chk_1/pay"
    assert normalize_checkout_url("https://pay.chargily.dz/checkouts/chk_1/pay") == "https://pay.chargily.dz/checkouts/chk_1/pay"
    assert normalize_checkout_url("http://example.com/x") == "http://example.com/x"
    assert normalize_checkout_url(None) is None


def test_checkout_freezes_price_and_calls_chargily(fake_chargily):
    merchant_id, headers = _merchant()
    response = _buy(headers, interval="year", code="pro", payment_method="cib", locale="fr")
    assert response.status_code == 201, response.text
    body = fake_chargily.created[-1]
    assert body["amount"] == 66_200  # 12 months at 20% off
    assert body["payment_method"] == "cib" and body["locale"] == "fr"
    assert body["webhook_endpoint"] == "https://api.ordium.test/api/v1/billing/chargily/webhook"
    assert body["success_url"].startswith("https://app.ordium.test/dashboard?billing_payment=")
    assert body["metadata"]["merchant_id"] == str(merchant_id)
    assert response.json()["checkout_url"].endswith("/pay")
    with SessionLocal() as db:
        payment = db.query(BillingPayment).filter(BillingPayment.merchant_id == merchant_id).one()
        assert (payment.status, payment.amount_dzd, payment.orders_granted) == ("pending", 66_200, 3_000)


def test_checkout_rules(fake_chargily, monkeypatch):
    _, test_headers = _merchant(environment="test")
    assert _buy(test_headers).status_code == 403
    _, headers = _merchant()
    assert _buy(headers, code="gold").status_code == 400
    assert _buy(headers, interval=None).status_code == 400
    assert _buy(headers, kind="credits", code="credits_999", interval=None).status_code == 400
    future = datetime.now(UTC) + timedelta(days=20)
    _, business = _merchant(plan_code="business", monthly_order_limit=10_000, plan_interval="month",
                            plan_started_at=datetime.now(UTC) - timedelta(days=10), plan_expires_at=future)
    downgrade = _buy(business, code="starter")
    assert downgrade.status_code == 409 and downgrade.json()["detail"] == "downgrade_while_active"
    monkeypatch.setattr(settings, "billing_enabled", False)
    assert _buy(headers).status_code == 503


def test_checkout_provider_failure_is_reported(monkeypatch):
    def failing(request):
        return httpx.Response(500, json={"message": "down"})
    monkeypatch.setattr(billing_service, "ChargilyClient",
                        lambda: ChargilyClient(transport=httpx.MockTransport(failing)))
    merchant_id, headers = _merchant()
    response = _buy(headers)
    assert response.status_code == 502
    with SessionLocal() as db:
        assert db.query(BillingPayment).filter(BillingPayment.merchant_id == merchant_id).one().status == "failed"


def test_real_client_request_shape():
    seen = {}

    def handler(request):
        seen["auth"] = request.headers["Authorization"]
        seen["url"] = str(request.url)
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"id": "chk_1", "status": "pending", "amount": 1000, "currency": "dzd",
                                         "livemode": False, "checkout_url": "https://pay.chargily.dz/x"})
    checkout = ChargilyClient(secret_key=SECRET, transport=httpx.MockTransport(handler)).create_checkout(
        amount=1000, success_url="s", failure_url="f", webhook_endpoint="w", payment_method="edahabia",
        locale="ar", description="d", metadata={"payment_id": "p"})
    assert seen["auth"] == f"Bearer {SECRET}"
    assert seen["url"] == "https://pay.chargily.net/test/api/v2/checkouts"
    assert seen["body"]["currency"] == "dzd" and seen["body"]["chargily_pay_fees_allocation"] == "merchant"
    assert checkout.id == "chk_1"


# ---- webhook ----------------------------------------------------------------

def test_webhook_signature_is_required():
    raw, headers = _signed(_event("nope"))
    assert client.post("/api/v1/billing/chargily/webhook", content=raw,
                       headers={"Content-Type": "application/json"}).status_code == 400
    assert client.post("/api/v1/billing/chargily/webhook", content=raw,
                       headers={**headers, "signature": "0" * 64}).status_code == 403
    # Signed with the raw bytes: a re-serialised body does not verify.
    assert not verify_signature(json.dumps(json.loads(raw), indent=2).encode(), headers["signature"], SECRET)
    assert client.post("/api/v1/billing/chargily/webhook", content=raw, headers=headers).status_code == 200


def test_paid_plan_activates_once(fake_chargily):
    merchant_id, headers = _merchant()
    _buy(headers)
    checkout_id = fake_chargily.created[-1]["id"]
    assert _pay(checkout_id, 2900).status_code == 200
    assert _pay(checkout_id, 2900).status_code == 200  # replay
    with SessionLocal() as db:
        merchant = db.get(Merchant, merchant_id)
        assert merchant.plan_code == "starter" and merchant.monthly_order_limit == 1000
        started = merchant.plan_started_at.replace(tzinfo=UTC)
        expires = merchant.plan_expires_at.replace(tzinfo=UTC)
        assert expires == usage_service.add_months(started, 1)
        payment = db.query(BillingPayment).filter(BillingPayment.merchant_id == merchant_id).one()
        assert payment.status == "paid" and payment.chargily_fees_dzd == 37
        activated = db.query(Notification).filter(Notification.merchant_id == merchant_id,
                                                  Notification.notification_type == "billing.plan_activated").count()
    assert activated == 1


def test_renewal_extends_and_upgrade_carries_unused_value(fake_chargily):
    merchant_id, headers = _merchant()
    _buy(headers)
    _pay(fake_chargily.created[-1]["id"], 2900)
    with SessionLocal() as db:
        first_expiry = db.get(Merchant, merchant_id).plan_expires_at.replace(tzinfo=UTC)
    _buy(headers)  # renew the same plan
    _pay(fake_chargily.created[-1]["id"], 2900)
    with SessionLocal() as db:
        merchant = db.get(Merchant, merchant_id)
        assert merchant.plan_expires_at.replace(tzinfo=UTC) == usage_service.add_months(first_expiry, 1)
    _buy(headers, code="business")
    _pay(fake_chargily.created[-1]["id"], 19_900)
    with SessionLocal() as db:
        merchant = db.get(Merchant, merchant_id)
        assert merchant.plan_code == "business" and merchant.monthly_order_limit == 10_000
        # The upgrade restarts the cycle now, and the two unused Starter months (5,800 DZD)
        # become extra Business days at 19,900 / 30 a day: 8 whole days.
        expires = merchant.plan_expires_at.replace(tzinfo=UTC)
        base = usage_service.add_months(datetime.now(UTC), 1)
        assert base + timedelta(days=7) < expires < base + timedelta(days=9)


def test_paid_credit_pack_adds_one_lot(fake_chargily):
    merchant_id, headers = _merchant()
    assert _buy(headers, kind="credits", code="credits_1000", interval=None).status_code == 201
    checkout_id = fake_chargily.created[-1]["id"]
    _pay(checkout_id, 3500)
    _pay(checkout_id, 3500)
    with SessionLocal() as db:
        lots = db.query(CreditLot).filter(CreditLot.merchant_id == merchant_id).all()
        assert len(lots) == 1 and lots[0].remaining == 1000
        assert lots[0].expires_at.replace(tzinfo=UTC) > datetime.now(UTC) + timedelta(days=360)
    usage = client.get("/api/v1/billing/catalog", headers=headers).json()["usage"]
    assert usage["credits_remaining"] == 1000


def test_amount_mismatch_or_failure_grants_nothing(fake_chargily):
    merchant_id, headers = _merchant()
    _buy(headers)
    _pay(fake_chargily.created[-1]["id"], 100)  # not what was charged
    _buy(headers, kind="credits", code="credits_250", interval=None)
    _pay(fake_chargily.created[-1]["id"], 1000, status="failed")
    with SessionLocal() as db:
        assert db.get(Merchant, merchant_id).plan_code == "free"
        assert db.query(CreditLot).filter(CreditLot.merchant_id == merchant_id).count() == 0
        statuses = sorted((p.status, p.error or "") for p in
                          db.query(BillingPayment).filter(BillingPayment.merchant_id == merchant_id))
    assert statuses == [("failed", ""), ("pending", "paid_but_amount_mismatch")]


def test_return_page_refresh_fulfils_without_webhook(fake_chargily):
    merchant_id, headers = _merchant()
    payment_id = _buy(headers, kind="credits", code="credits_250", interval=None).json()["payment_id"]
    checkout_id = fake_chargily.created[-1]["id"]
    assert client.get(f"/api/v1/billing/payments/{payment_id}", headers=headers).json()["status"] == "pending"
    fake_chargily.states[checkout_id]["status"] = "paid"
    assert client.get(f"/api/v1/billing/payments/{payment_id}", headers=headers).json()["status"] == "paid"
    _pay(checkout_id, 1000)  # the late webhook changes nothing
    with SessionLocal() as db:
        assert db.query(CreditLot).filter(CreditLot.merchant_id == merchant_id).count() == 1
    _, other = _merchant()
    assert client.get(f"/api/v1/billing/payments/{payment_id}", headers=other).status_code == 404
    history = client.get("/api/v1/billing/payments", headers=headers).json()["items"]
    assert [item["status"] for item in history] == ["paid"]


# ---- plan limits ------------------------------------------------------------

def _dashboard_merchant(**fields):
    """A merchant-wide key, like the dashboard's."""
    with SessionLocal() as db:
        merchant = Merchant(name="L", email=f"l-{uuid4()}@ordium.local", status=MerchantStatus.ACTIVE, **fields)
        db.add(merchant)
        db.flush()
        store = Store(merchant_id=merchant.id, name="Main", slug=f"l-{uuid4().hex[:8]}", is_active=True)
        db.add(store)
        db.flush()
        _, raw = ApiKeyService(db).create_key(
            merchant, "dash", "live", ["metrics:read", "keys:manage", "shipping:read", "shipping:write"],
            key_kind="system")
        db.commit()
        return merchant.id, store.id, {"Authorization": f"Bearer {raw}"}


def _active(code, limit):
    now = datetime.now(UTC)
    return dict(plan_code=code, monthly_order_limit=limit, plan_interval="month",
                plan_started_at=now - timedelta(days=1), plan_expires_at=now + timedelta(days=29))


def _connect(headers, store_id):
    return client.post("/api/v1/integrations/connections", headers=headers, json={
        "store_id": str(store_id), "platform": "woocommerce",
        "external_store_id": f"https://shop-{uuid4().hex[:8]}.example", "display_name": "Shop"})


@pytest.mark.plan_limits
def test_free_plan_allows_one_store_and_one_connection():
    _, store_id, headers = _dashboard_merchant()
    second = client.post("/api/v1/stores", headers=headers, json={"name": "Second"})
    assert second.status_code == 402 and second.json()["detail"] == "plan_limit:stores"
    assert _connect(headers, store_id).status_code == 201
    again = _connect(headers, store_id)
    assert again.status_code == 402 and again.json()["detail"] == "plan_limit:connections"


@pytest.mark.plan_limits
def test_starter_has_one_store_pro_has_more():
    _, _, starter = _dashboard_merchant(**_active("starter", 1000))
    assert client.post("/api/v1/stores", headers=starter, json={"name": "Second"}).status_code == 402
    _, _, pro = _dashboard_merchant(**_active("pro", 3000))
    assert client.post("/api/v1/stores", headers=pro, json={"name": "Second"}).status_code == 201
    assert client.post("/api/v1/stores", headers=pro, json={"name": "Third"}).status_code == 201


@pytest.mark.plan_limits
def test_free_plan_has_no_shipping():
    merchant_id, _, headers = _dashboard_merchant()
    assert client.get("/api/v1/shipping/carriers", headers=headers).status_code == 200  # reading stays open
    for path in ("/api/v1/shipping/carriers", "/api/v1/shipping/shipments", "/api/v1/shipping/routes"):
        refused = client.post(path, headers=headers, json={})
        assert refused.status_code == 402, path
        assert refused.json()["detail"] == "plan_feature_unavailable:shipping"
    # Winding down what exists is still allowed (404: no such shipment here).
    assert client.post(f"/api/v1/shipping/shipments/{uuid4()}/cancel", headers=headers).status_code != 402

    from app.models.enums import RiskDecision
    from app.services.shipping_service import ShippingService
    with SessionLocal() as db:
        merchant = db.get(Merchant, merchant_id)
        order = type("O", (), {"merchant_id": merchant_id})()
        assert ShippingService(db).on_decision(order, merchant, RiskDecision.REVIEW) is None


@pytest.mark.plan_limits
def test_paid_plan_reopens_shipping(fake_chargily):
    _, _, headers = _dashboard_merchant()
    assert client.post("/api/v1/shipping/carriers", headers=headers, json={}).status_code == 402
    _buy(headers)
    _pay(fake_chargily.created[-1]["id"], 2900)
    entitlements = client.get("/api/v1/billing/catalog", headers=headers).json()["entitlements"]
    assert entitlements["shipping"] is True and entitlements["plan_code"] == "starter"
    assert client.post("/api/v1/shipping/carriers", headers=headers, json={}).status_code == 422  # past the plan check
