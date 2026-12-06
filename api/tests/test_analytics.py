"""Store analytics: metric definitions, filters, periods and data isolation."""
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from app.db.database import SessionLocal
from app.main import app
from app.models.address_identifier import AddressIdentifier
from app.models.carrier_account import CarrierAccount
from app.models.carrier_warehouse import CarrierWarehouse
from app.models.enums import MerchantStatus, OrderStatus, RiskDecision, RiskEventType
from app.models.merchant import Merchant
from app.models.order import Order
from app.models.order_confirmation_attempt import OrderConfirmationAttempt
from app.models.order_item import OrderItem
from app.models.phone_identifier import PhoneIdentifier
from app.models.product import Product, StockLevel
from app.models.risk_assessment import RiskAssessment
from app.models.risk_event import RiskEvent
from app.models.shipment import Shipment
from app.models.store import Store
from app.services.analytics_service import (
    AnalyticsInputError, AnalyticsScope, AnalyticsService, bucket_keys, choose_granularity, mask_phone, resolve_period,
)
from app.services.api_key_service import ApiKeyService

client = TestClient(app)
ALGIERS = ZoneInfo("Africa/Algiers")
# Reporting window used by most tests: 2026-03-10 .. 2026-03-19 (Algiers dates).
FROM, TO = "2026-03-10", "2026-03-19"
IN_PERIOD = datetime(2026, 3, 12, 9, 0, tzinfo=timezone.utc)
PREVIOUS = datetime(2026, 3, 5, 9, 0, tzinfo=timezone.utc)  # inside the previous 10 days
BEFORE = datetime(2026, 2, 1, 9, 0, tzinfo=timezone.utc)


class World:
    def __init__(self):
        db = SessionLocal()
        self.db = db
        self.merchant = Merchant(name="Analytics", email=f"an-{uuid4()}@ordium.local", status=MerchantStatus.ACTIVE)
        db.add(self.merchant); db.flush()
        self.store_a = Store(merchant_id=self.merchant.id, name="Store A", slug=f"a-{uuid4().hex[:8]}")
        self.store_b = Store(merchant_id=self.merchant.id, name="Store B", slug=f"b-{uuid4().hex[:8]}")
        db.add_all([self.store_a, self.store_b]); db.flush()
        svc = ApiKeyService(db)
        live, self.raw_live = svc.create_key(self.merchant, "live", "live", ["orders:read"], store_id=self.store_a.id)
        live.store_id = None  # unbound: may report on any store of the merchant
        _, self.raw_live_a = svc.create_key(self.merchant, "live-a", "live", ["orders:read"], store_id=self.store_a.id)
        test, self.raw_test = svc.create_key(self.merchant, "test", "test", ["orders:read"], store_id=self.store_a.id)
        test.store_id = None
        _, self.raw_noscope = svc.create_key(self.merchant, "noscope", "live", ["inventory:read"], store_id=self.store_a.id)
        db.commit()
        self.n = 0

    def headers(self, raw=None):
        return {"Authorization": f"Bearer {raw or self.raw_live}"}

    def order(self, created_at=IN_PERIOD, status=OrderStatus.PENDING, amount="1000", currency="DZD", store=None,
              environment="live", phone=None, wilaya=None, source="api", merchant=None):
        self.n += 1
        phone_id = None
        if phone:
            existing = self.db.query(PhoneIdentifier).filter(PhoneIdentifier.phone == phone).first()
            if existing is None:
                existing = PhoneIdentifier(phone=phone)
                self.db.add(existing); self.db.flush()
            phone_id = existing.id
        address_id = None
        if wilaya:
            address = AddressIdentifier(normalized_address=f"addr {uuid4()}", wilaya=wilaya, commune="c",
                                        address_hash=uuid4().hex)
            self.db.add(address); self.db.flush()
            address_id = address.id
        order = Order(merchant_id=(merchant or self.merchant).id, store_id=(store or self.store_a).id,
                      external_order_id=f"AN-{uuid4().hex[:10]}", environment=environment, status=status,
                      total_amount=Decimal(amount), currency=currency, first_name="Amina", last_name="B",
                      source=source, phone_identifier_id=phone_id, address_identifier_id=address_id,
                      created_at=created_at)
        self.db.add(order); self.db.flush()
        return order

    def attempt(self, order, outcome, after=timedelta(hours=1), channel="manual_call"):
        self.db.add(OrderConfirmationAttempt(order_id=order.id, merchant_id=order.merchant_id, store_id=order.store_id,
                                             environment=order.environment, channel=channel, outcome=outcome,
                                             created_at=order.created_at + after))
        self.db.flush()

    def shipment(self, order, status, dispatched=None, delivered=None, carrier=None, created=None):
        s = Shipment(merchant_id=order.merchant_id, store_id=order.store_id, order_id=order.id, environment=order.environment,
                     status=status, idempotency_key=uuid4().hex, dispatched_at=dispatched, delivered_at=delivered,
                     carrier_account_id=carrier.id if carrier else None, created_at=created or order.created_at)
        self.db.add(s); self.db.flush()
        return s

    def risk(self, order, score, decision, signals=(), created_at=None):
        ra = RiskAssessment(order_id=order.id, score=score, decision=decision, model_version="t", rules_version="t",
                            created_at=created_at or order.created_at)
        self.db.add(ra); self.db.flush()
        for signal, impact in signals:
            self.db.add(RiskEvent(risk_assessment_id=ra.id, event_type=signal, score_impact=impact))
        self.db.flush()
        return ra

    def carrier(self, name="Yalidine", environment="live"):
        account = CarrierAccount(merchant_id=self.merchant.id, store_id=self.store_a.id, environment=environment,
                                 carrier_code=name.lower(), display_name=name)
        self.db.add(account); self.db.flush()
        return account

    def commit(self):
        self.db.commit()

    def report(self, sections="all", raw=None, **params):
        query = {"sections": sections, "preset": "custom", "from": FROM, "to": TO, **params}
        response = client.get("/api/v1/analytics/report", params=query, headers=self.headers(raw))
        assert response.status_code == 200, response.text
        return response.json()


@pytest.fixture
def world():
    w = World()
    yield w
    w.db.rollback()
    w.db.close()


def _seed_core(w: World):
    hour = timedelta(hours=1)
    o1 = w.order(status=OrderStatus.DELIVERED, amount="1000", phone="0550000001", wilaya="16")
    w.attempt(o1, "confirmed")
    w.shipment(o1, "delivered", dispatched=IN_PERIOD + 2 * hour, delivered=IN_PERIOD + 2 * hour + timedelta(days=2))
    o2 = w.order(status=OrderStatus.RETURNED, amount="3000", phone="0550000002", wilaya="Oran")
    w.attempt(o2, "no_answer", after=timedelta(minutes=10))
    w.attempt(o2, "confirmed")
    w.shipment(o2, "returned", dispatched=IN_PERIOD + 3 * hour)
    o3 = w.order(status=OrderStatus.CANCELLED, amount="2000", phone="0550000003")
    w.attempt(o3, "cancelled")
    w.order(status=OrderStatus.PENDING, amount="500")  # new: no attempt
    o5 = w.order(status=OrderStatus.PENDING, amount="500")
    w.attempt(o5, "no_answer")  # awaiting confirmation, outcome unknown
    o6 = w.order(status=OrderStatus.SHIPPED, amount="4000", phone="0550000001")
    w.shipment(o6, "in_transit", dispatched=IN_PERIOD + hour)
    w.order(created_at=PREVIOUS, status=OrderStatus.DELIVERED, amount="1000")
    w.order(created_at=BEFORE, status=OrderStatus.DELIVERED, amount="99999")
    w.commit()
    return o1, o2, o3, o5, o6


def test_overview_metric_definitions(world):
    _seed_core(world)
    data = world.report()
    m = data["overview"]["metrics"]
    assert m["total_orders"]["value"] == 6
    assert m["total_orders"]["previous"] == 1
    assert m["total_orders"]["change_pct"] == 500.0
    assert m["new_orders"]["value"] == 1
    assert m["awaiting_confirmation"]["value"] == 1
    assert m["delivered_orders"]["value"] == 1 and m["returned_orders"]["value"] == 1
    assert data["overview"]["total_value"] == [{"currency": "DZD", "amount": 11000.0}]
    assert data["overview"]["delivered_value"] == [{"currency": "DZD", "amount": 1000.0}]
    assert m["aov"]["value"] == round(11000 / 6, 2)
    # Delivered / (delivered + returned): open and cancelled orders are excluded.
    assert m["delivery_success_rate"]["value"] == 50.0
    assert m["return_rate"]["value"] == 50.0
    assert m["cancellation_rate"]["value"] == round(1 / 6 * 100, 1)
    # Latest decisive attempts: o1 confirmed, o2 confirmed (after no_answer), o3 cancelled.
    assert m["confirmation_rate"]["value"] == round(2 / 3 * 100, 1)
    assert m["confirmation_rate"]["sample"] == 3
    assert len(data["overview"]["series"]) == 10
    assert sum(p["orders"] for p in data["overview"]["series"]) == 6


def test_confirmation_and_shipping_definitions(world):
    _seed_core(world)
    data = world.report("confirmation,shipping")
    conf = data["confirmation"]
    assert conf["confirmed"] == 2 and conf["rejected"] == 1 and conf["unresolved"] == 1
    assert conf["untouched_pending"] == 1
    assert conf["requiring_confirmation"] == 5
    assert conf["avg_seconds_to_confirmation"] == pytest.approx(3600, abs=1)
    assert conf["attempt_outcomes"] == {"confirmed": 2, "no_answer": 2, "cancelled": 1}
    ship = data["shipping"]
    assert (ship["total"], ship["delivered"], ship["returned"], ship["in_transit"]) == (3, 1, 1, 1)
    assert ship["delivery_success_rate"] == 50.0
    # Only the delivered shipment has both timestamps.
    assert ship["avg_dispatch_to_delivery_seconds"] == pytest.approx(2 * 86400, abs=1)
    assert ship["timed_deliveries"] == 1
    assert ship["shipping_costs"] is None


def test_wrong_number_and_duplicate_count_as_cancelled(world):
    """D3: wrong_number / duplicate cancel the order, so they are decisive (cancelled
    side); callback results stay undecided."""
    confirmed = world.order(status=OrderStatus.CONFIRMED)
    world.attempt(confirmed, "confirmed")
    wrong = world.order(status=OrderStatus.CANCELLED)
    world.attempt(wrong, "no_answer", after=timedelta(minutes=10))
    world.attempt(wrong, "wrong_number")
    dup = world.order(status=OrderStatus.CANCELLED)
    world.attempt(dup, "duplicate", channel="whatsapp")
    later = world.order(status=OrderStatus.PENDING)
    world.attempt(later, "callback")
    legacy = world.order(status=OrderStatus.PENDING)
    world.attempt(legacy, "callback_requested")
    world.commit()
    data = world.report("overview,confirmation")
    conf = data["confirmation"]
    assert conf["confirmed"] == 1 and conf["rejected"] == 2 and conf["unresolved"] == 2
    assert conf["decided"] == 3 and conf["confirmation_rate"] == round(1 / 3 * 100, 1)
    channels = {e["channel"]: e for e in conf["by_channel"]}
    assert channels["manual_call"]["rejected"] == 1 and channels["whatsapp"]["rejected"] == 1
    assert data["overview"]["metrics"]["confirmation_rate"]["sample"] == 3


def test_empty_dataset_has_no_division_by_zero(world):
    world.commit()
    data = world.report()
    m = data["overview"]["metrics"]
    assert m["total_orders"]["value"] == 0
    assert m["aov"]["value"] is None
    assert m["delivery_success_rate"]["value"] is None
    assert m["total_orders"]["change_pct"] is None
    assert data["confirmation"]["confirmation_rate"] is None
    assert data["shipping"]["delivery_success_rate"] is None
    assert data["customers"]["repeat_customer_rate"] is None
    assert data["risk"]["avg_score"] is None
    assert data["products"]["top_by_units"] == []
    assert data["insights"] == []
    assert all(p["orders"] == 0 for p in data["overview"]["series"])


def test_period_boundaries_follow_store_timezone(world):
    start = datetime(2026, 3, 9, 23, 0, tzinfo=timezone.utc)  # 2026-03-10 00:00 in Algiers
    end = datetime(2026, 3, 19, 23, 0, tzinfo=timezone.utc)  # 2026-03-20 00:00 in Algiers
    world.order(created_at=start)  # first instant: included
    world.order(created_at=start - timedelta(seconds=1))  # previous local day: excluded
    world.order(created_at=end - timedelta(seconds=1))  # last instant: included
    world.order(created_at=end)  # next local day: excluded
    world.commit()
    data = world.report("overview")
    assert data["overview"]["metrics"]["total_orders"]["value"] == 2
    assert data["overview"]["metrics"]["total_orders"]["previous"] == 1
    series = data["overview"]["series"]
    assert series[0]["bucket"] == "2026-03-10T00:00" and series[0]["orders"] == 1
    assert series[-1]["bucket"] == "2026-03-19T00:00" and series[-1]["orders"] == 1


def test_previous_period_has_equal_length():
    now = datetime(2026, 3, 15, 12, tzinfo=timezone.utc)
    start, end, tz = resolve_period("this_month", None, None, "Africa/Algiers", now=now)
    scope = AnalyticsScope(uuid4(), "live", None, start, end, tz, "day")
    prev = scope.previous()
    assert end - start == prev.end - prev.start == timedelta(days=15)
    assert prev.end == start
    start, end, _ = resolve_period("today", None, None, "Africa/Algiers", now=datetime(2026, 3, 15, 23, 30, tzinfo=timezone.utc))
    assert start == datetime(2026, 3, 15, 23, 0, tzinfo=timezone.utc)  # already the 16th in Algiers
    start, end, _ = resolve_period("previous_month", None, None, "Africa/Algiers", now=now)
    assert (end - start).days == 28
    with pytest.raises(AnalyticsInputError):
        resolve_period("custom", date(2026, 3, 10), date(2026, 3, 1), "Africa/Algiers")
    with pytest.raises(AnalyticsInputError):
        resolve_period("custom", date(2024, 1, 1), date(2026, 1, 1), "Africa/Algiers")
    with pytest.raises(AnalyticsInputError):
        resolve_period("today", None, None, "Mars/Olympus")
    assert choose_granularity(None, start, start + timedelta(days=1)) == "hour"
    assert choose_granularity("hour", start, start + timedelta(days=30)) == "day"
    assert len(bucket_keys(start, start + timedelta(days=14), ALGIERS, "week")) in (2, 3)


def test_test_and_live_environments_never_mix(world):
    world.order(status=OrderStatus.DELIVERED, amount="1000")
    world.order(status=OrderStatus.DELIVERED, amount="7000", environment="test")
    world.order(status=OrderStatus.DELIVERED, amount="9000", environment="test")
    world.commit()
    live = world.report("overview")
    test = world.report("overview", raw=world.raw_test)
    assert live["meta"]["environment"] == "live" and test["meta"]["environment"] == "test"
    assert live["overview"]["metrics"]["total_orders"]["value"] == 1
    assert test["overview"]["metrics"]["total_orders"]["value"] == 2
    assert test["overview"]["total_value"] == [{"currency": "DZD", "amount": 16000.0}]


def test_merchant_isolation(world):
    other = Merchant(name="Other", email=f"o-{uuid4()}@ordium.local", status=MerchantStatus.ACTIVE)
    world.db.add(other); world.db.flush()
    other_store = Store(merchant_id=other.id, name="Other", slug=f"o-{uuid4().hex[:8]}")
    world.db.add(other_store); world.db.flush()
    world.order(merchant=other, store=other_store, status=OrderStatus.DELIVERED)
    world.order()
    world.commit()
    data = world.report("overview,orders")
    assert data["overview"]["metrics"]["total_orders"]["value"] == 1
    response = client.get("/api/v1/analytics/report", params={"store_id": str(other_store.id)}, headers=world.headers())
    assert response.status_code == 404


def test_store_isolation_and_all_stores_view(world):
    world.order(store=world.store_a, status=OrderStatus.DELIVERED)
    world.order(store=world.store_b, status=OrderStatus.RETURNED)
    world.order(store=world.store_b, status=OrderStatus.DELIVERED)
    world.commit()
    only_a = world.report("overview,orders", store_id=str(world.store_a.id))
    assert only_a["meta"]["store_name"] == "Store A"
    assert only_a["overview"]["metrics"]["total_orders"]["value"] == 1
    assert only_a["orders"]["by_store"] == []
    every = world.report("overview,orders")
    assert every["meta"]["all_stores"] is True
    assert every["overview"]["metrics"]["total_orders"]["value"] == 3
    by_store = {row["name"]: row for row in every["orders"]["by_store"]}
    assert by_store["Store B"]["orders"] == 2 and by_store["Store B"]["delivery_success_rate"] == 50.0
    # A store-bound key cannot read another store.
    response = client.get("/api/v1/analytics/report", params={"store_id": str(world.store_b.id)},
                          headers=world.headers(world.raw_live_a))
    assert response.status_code == 403
    bound = world.report("overview", raw=world.raw_live_a)
    assert bound["overview"]["metrics"]["total_orders"]["value"] == 1


def test_joins_do_not_double_count(world):
    order = world.order(status=OrderStatus.DELIVERED, amount="700")
    world.db.add_all([
        OrderItem(order_id=order.id, product_name="Sneaker", sku="SNK-1", quantity=2, unit_price=Decimal("100")),
        OrderItem(order_id=order.id, product_name="Sneaker", sku=" snk-1 ", quantity=3, unit_price=Decimal("100")),
        OrderItem(order_id=order.id, product_name="Sock", sku=None, quantity=1, unit_price=Decimal("200")),
    ])
    world.attempt(order, "no_answer", after=timedelta(minutes=5))
    world.attempt(order, "confirmed")
    world.attempt(order, "confirmed", after=timedelta(hours=2))
    world.risk(order, 60, RiskDecision.REVIEW, [(RiskEventType.PHONE_REUSED, 20), (RiskEventType.NEW_DEVICE, 10)])
    world.commit()
    data = world.report()
    assert data["overview"]["metrics"]["total_orders"]["value"] == 1
    assert data["overview"]["total_value"] == [{"currency": "DZD", "amount": 700.0}]
    assert data["confirmation"]["confirmed"] == 1
    assert data["confirmation"]["avg_seconds_to_confirmation"] == pytest.approx(3600, abs=1)  # first confirmation
    sneaker = next(p for p in data["products"]["top_by_units"] if p["key"] == "snk-1")
    assert (sneaker["units"], sneaker["value"], sneaker["orders"]) == (5, 500.0, 1)
    sock = next(p for p in data["products"]["top_by_units"] if p["key"] == "sock")
    assert sock["value"] == 200.0
    assert data["risk"]["evaluated"] == 1
    assert {s["signal"]: s["orders"] for s in data["risk"]["signals"]} == {"phone_reused": 1, "new_device": 1}


def test_missing_timestamps_are_excluded_from_durations(world):
    a = world.order(status=OrderStatus.DELIVERED)
    world.shipment(a, "delivered", dispatched=None, delivered=IN_PERIOD + timedelta(days=1))
    b = world.order(status=OrderStatus.DELIVERED)
    world.shipment(b, "delivered", dispatched=IN_PERIOD, delivered=IN_PERIOD + timedelta(days=3))
    world.commit()
    ship = world.report("shipping")["shipping"]
    assert ship["delivered"] == 2
    assert ship["timed_deliveries"] == 1
    assert ship["avg_dispatch_to_delivery_seconds"] == pytest.approx(3 * 86400, abs=1)
    assert ship["avg_confirmation_to_dispatch_seconds"] is None  # no confirmation records


def test_multiple_currencies_are_never_summed_together(world):
    world.order(amount="1000", currency="DZD")
    world.order(amount="3000", currency="DZD")
    world.order(amount="50", currency="EUR")
    world.commit()
    ov = world.report("overview")["overview"]
    assert ov["mixed_currencies"] is True
    assert ov["primary_currency"] == "DZD"
    assert {m["currency"]: m["amount"] for m in ov["total_value"]} == {"DZD": 4000.0, "EUR": 50.0}
    assert ov["metrics"]["aov"]["value"] == 2000.0  # DZD orders only


def test_shipment_status_classification(world):
    for status in ("pending_dispatch", "accepted", "picked_up", "out_for_delivery", "delivery_attempt_failed",
                   "returning", "dispatch_failed", "cancelled", "delivered"):
        world.shipment(world.order(), status)
    world.commit()
    ship = world.report("shipping")["shipping"]
    assert ship["awaiting_dispatch"] == 2
    assert ship["in_transit"] == 3
    assert ship["returning"] == 1 and ship["returned"] == 0
    assert ship["dispatch_failed"] == 1 and ship["cancelled"] == 1
    # "returning" is not terminal: one delivered of one terminal outcome.
    assert ship["terminal"] == 1 and ship["delivery_success_rate"] == 100.0


def test_customer_identity_uses_normalised_phone(world):
    world.commit()
    payload = {"first_name": "Store", "last_name": "Customer", "wilaya": "Algiers", "commune": "Bab Ezzouar",
               "address": "1 Store Street", "total_amount": "5000.00", "currency": "DZD"}
    from app.services.api_key_service import ApiKeyService as Svc
    with SessionLocal() as db:
        merchant = db.get(Merchant, world.merchant.id)
        _, raw = Svc(db).create_key(merchant, "writer", "live", ["orders:read", "orders:write"], store_id=world.store_a.id)
        db.commit()
    for idx, phone in enumerate(("0555123456", "+213555123456", "00213 555 12 34 56")):
        r = client.post("/api/v1/orders", json={**payload, "external_order_id": f"CUST-{uuid4().hex[:6]}-{idx}", "phone": phone},
                        headers={"Authorization": f"Bearer {raw}"})
        assert r.status_code == 201, r.text
    today = datetime.now(ALGIERS).date().isoformat()
    data = client.get("/api/v1/analytics/report", params={"sections": "customers", "preset": "custom", "from": today, "to": today},
                      headers={"Authorization": f"Bearer {raw}"}).json()["customers"]
    assert data["unique_customers"] == 1
    assert data["repeat_customer_rate"] == 100.0
    assert data["avg_orders_per_customer"] == 3.0
    assert data["new_customers"] == 1
    top = data["top_customers"][0]
    assert "123456" not in (top["phone_masked"] or "")


def test_customers_new_vs_returning(world):
    world.order(created_at=BEFORE, phone="0661000001")
    world.order(phone="0661000001", status=OrderStatus.RETURNED)
    world.order(phone="0661000001", status=OrderStatus.RETURNED)
    world.order(phone="0661000002")
    world.commit()
    data = world.report("customers,orders")
    c = data["customers"]
    assert c["unique_customers"] == 2
    assert c["new_customers"] == 1 and c["returning_customers"] == 1
    assert c["repeat_customer_rate"] == 50.0
    assert c["multi_return_customers"] == 1
    assert data["orders"]["new_vs_repeat"] == {"new": 1, "repeat": 2, "unknown": 0}


def test_risk_uses_latest_assessment_and_thresholds(world):
    a = world.order()
    world.risk(a, 90, RiskDecision.REJECT, created_at=IN_PERIOD)
    world.risk(a, 20, RiskDecision.ALLOW, [(RiskEventType.TRUSTED_CUSTOMER_HISTORY, -10)], created_at=IN_PERIOD + timedelta(minutes=5))
    b = world.order()
    world.risk(b, 85, RiskDecision.REJECT, [(RiskEventType.VPN_DETECTED, 40)])
    world.order()  # not evaluated
    world.commit()
    risk = world.report("risk")["risk"]
    assert risk["evaluated"] == 2
    assert risk["decisions"] == {"allow": 1, "review": 0, "reject": 1}
    assert risk["levels"] == {"low": 1, "medium": 0, "high": 1}
    assert risk["avg_score"] == 52.5
    assert [s["signal"] for s in risk["signals"]] == ["vpn_detected"]  # negative impacts are not risk signals
    assert risk["disclaimer"] == "risk_decisions_are_not_fraud_verdicts"
    assert "false_positive_rate" not in risk


def test_filters_apply_to_every_section(world):
    good = world.order(status=OrderStatus.DELIVERED, source="shopify")
    world.risk(good, 10, RiskDecision.ALLOW)
    world.shipment(good, "delivered", dispatched=IN_PERIOD, delivered=IN_PERIOD + timedelta(days=1))
    bad = world.order(status=OrderStatus.RETURNED, source="woocommerce")
    world.risk(bad, 70, RiskDecision.REVIEW)
    world.shipment(bad, "returned", dispatched=IN_PERIOD)
    world.commit()
    reviewed = world.report("overview,shipping,risk", risk_decision="review")
    assert reviewed["overview"]["metrics"]["total_orders"]["value"] == 1
    assert reviewed["shipping"]["total"] == 1 and reviewed["shipping"]["returned"] == 1
    assert reviewed["risk"]["decisions"]["review"] == 1 and reviewed["risk"]["decisions"]["allow"] == 0
    shopify = world.report("overview,shipping", source="shopify")
    assert shopify["overview"]["metrics"]["delivery_success_rate"]["value"] == 100.0
    assert shopify["shipping"]["delivered"] == 1 and shopify["shipping"]["returned"] == 0
    delivered = world.report("overview", status="delivered")
    assert delivered["overview"]["metrics"]["total_orders"]["value"] == 1
    # Drill-down: the orders list honours the same window and source.
    meta = shopify["meta"]["period"]
    listed = client.get("/api/v1/orders", params={"created_from": meta["start"], "created_to": meta["end"], "source": "shopify",
                                                  "store_id": str(world.store_a.id)}, headers=world.headers()).json()
    assert listed["pagination"]["total"] == 1


def test_carrier_comparison(world):
    fast, slow = world.carrier("Fast"), world.carrier("Slow")
    for idx in range(3):
        o = world.order(status=OrderStatus.DELIVERED)
        world.shipment(o, "delivered", dispatched=IN_PERIOD, delivered=IN_PERIOD + timedelta(days=1), carrier=fast)
    o = world.order(status=OrderStatus.RETURNED)
    world.shipment(o, "returned", dispatched=IN_PERIOD, carrier=slow)
    world.commit()
    carriers = {c["name"]: c for c in world.report("shipping")["shipping"]["carriers"]}
    assert carriers["Fast"]["delivery_success_rate"] == 100.0 and carriers["Fast"]["shipments"] == 3
    assert carriers["Slow"]["return_rate"] == 100.0
    assert carriers["Fast"]["low_sample"] is True
    filtered = world.report("shipping", carrier_account_id=str(slow.id))["shipping"]
    assert filtered["total"] == 1


def test_geography_normalises_wilaya_text(world):
    world.order(wilaya="16", status=OrderStatus.DELIVERED, phone="0770000001")
    world.order(wilaya="Alger", status=OrderStatus.DELIVERED, phone="0770000001")
    world.order(wilaya="31 - Oran", status=OrderStatus.RETURNED)
    world.order(wilaya=None)
    world.commit()
    regions = {r["code"]: r for r in world.report("geography")["geography"]["regions"]}
    assert regions["16"]["orders"] == 2 and regions["16"]["customers"] == 1
    assert regions["unknown"]["orders"] >= 1


def test_inventory_respects_environment(world):
    product = Product(merchant_id=world.merchant.id, store_id=world.store_a.id, sku="INV-1", name="Inv", fulfillment="carrier")
    world.db.add(product); world.db.flush()
    test_account = world.carrier("Sandbox", environment="test")
    wh = CarrierWarehouse(carrier_account_id=test_account.id, external_id="w1", name="W")
    world.db.add(wh); world.db.flush()
    world.db.add_all([StockLevel(product_id=product.id, warehouse_id=None, on_hand=10, reserved=4, inbound=0),
                      StockLevel(product_id=product.id, warehouse_id=wh.id, on_hand=500, reserved=0, inbound=0)])
    world.commit()
    live = world.report("inventory")["inventory"]
    test = world.report("inventory", raw=world.raw_test)["inventory"]
    assert live["summary"]["on_hand"] == 10 and live["summary"]["available"] == 6 and live["summary"]["reserved"] == 4
    assert test["summary"]["on_hand"] == 510
    item = live["items"][0]
    assert item["days_of_stock"] is None  # no sales history: not estimated


def test_insights_require_minimum_sample(world):
    for _ in range(3):
        world.shipment(world.order(status=OrderStatus.RETURNED), "returned")
    world.commit()
    insights = world.report("insights")["insights"]
    assert not any(i["id"] in ("delivery_rate_change", "carrier_high_return", "wilaya_high_return") for i in insights)


def test_analytics_authorization_and_validation(world):
    world.commit()
    assert client.get("/api/v1/analytics/report").status_code == 401
    assert client.get("/api/v1/analytics/report", headers=world.headers(world.raw_noscope)).status_code == 403
    bad = [{"sections": "nope"}, {"preset": "forever"}, {"preset": "custom", "from": "2026-03-10"},
           {"preset": "custom", "from": "2024-01-01", "to": "2026-01-01"}, {"tz": "Nowhere/City"},
           {"status": "lost"}, {"risk_decision": "maybe"}, {"carrier_account_id": str(uuid4())}]
    for params in bad:
        assert client.get("/api/v1/analytics/report", params=params, headers=world.headers()).status_code in (404, 422), params


def test_mask_phone():
    assert mask_phone("0555123456") == "05••••••56"
    assert mask_phone(None) is None


def test_sqlite_service_direct_call_uses_fixed_now(world):
    o = world.order(created_at=datetime.now(timezone.utc) - timedelta(hours=30))
    world.commit()
    start, end, tz = resolve_period("last_7_days", None, None, "Africa/Algiers")
    scope = AnalyticsScope(world.merchant.id, "live", None, start, end, tz, "day")
    with SessionLocal() as db:
        attention = AnalyticsService(db, scope).attention()
    assert attention["stale_pending_confirmation"] == 1
    assert o.status == OrderStatus.PENDING
