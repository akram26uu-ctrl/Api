from datetime import datetime, timedelta, timezone
from decimal import Decimal
from uuid import UUID, uuid4

import pytest

from app.core.outcomes import is_bad_outcome
from app.db.database import SessionLocal
from app.models.address_identifier import AddressIdentifier
from app.models.carrier_account import CarrierAccount
from app.models.carrier_warehouse import CarrierWarehouse
from app.models.enums import MerchantStatus, OrderStatus, RiskDecision
from app.models.merchant import Merchant
from app.models.order import Order
from app.models.order_item import OrderItem
from app.models.order_outcome import OrderOutcome
from app.models.product import Product, StockLevel
from app.models.shipment import Shipment
from app.models.shipping_settings import ShippingRoute
from app.models.store import Store
from app.services.confirmation_service import apply_confirmation
from app.services.inventory_service import InventoryService
from app.services.shipping_service import ShipmentActionRefused, ShippingService
from app.services.shipping_settings_service import ShippingSettingsService


def _aware(v):
    return v if v.tzinfo else v.replace(tzinfo=timezone.utc)


@pytest.fixture
def db():
    with SessionLocal() as session:
        yield session
        session.rollback()


def _world(db, confirmation=False, linked=True, link_offset=-timedelta(hours=1), with_store=True):
    merchant = Merchant(name="Ship", email=f"ship-{uuid4()}@ordium.local", status=MerchantStatus.ACTIVE,
                        is_shadow_mode_enabled=False, whatsapp_confirmation_enabled=confirmation,
                        whatsapp_confirmation_decisions="allow,review")
    db.add(merchant)
    db.flush()
    store = Store(merchant_id=merchant.id, name="S", slug=f"s-{uuid4().hex[:8]}")
    db.add(store)
    db.flush()
    account = None
    if linked:
        account = _account(db, merchant, store, created_at=datetime.now(timezone.utc) + link_offset)
    return merchant, store, account


def _account(db, merchant, store, created_at=None, warehouses=("ORN", "ALG")):
    acc = CarrierAccount(merchant_id=merchant.id, store_id=store.id, environment="test", carrier_code="sandbox",
                         display_name=f"sb-{uuid4().hex[:4]}", status="active")
    if created_at is not None:
        acc.created_at = created_at
    db.add(acc)
    db.flush()
    for ext in warehouses:
        db.add(CarrierWarehouse(carrier_account_id=acc.id, external_id=ext, name=ext))
    db.flush()
    return acc


def _order(db, merchant, store, items=(), wilaya="Alger"):
    address = AddressIdentifier(normalized_address=f"a-{uuid4()}", wilaya=wilaya, commune="c",
                                address_hash=uuid4().hex + uuid4().hex)
    db.add(address)
    db.flush()
    order = Order(merchant_id=merchant.id, store_id=store.id if store else None, external_order_id=f"o-{uuid4()}",
                  status=OrderStatus.PENDING, total_amount=Decimal("100"), currency="DZD", first_name="A",
                  last_name="B", environment="test", data_origin="real", address_identifier_id=address.id)
    db.add(order)
    db.flush()
    for sku, qty in items:
        db.add(OrderItem(order_id=order.id, sku=sku, product_name=sku, quantity=qty, unit_price=Decimal("10")))
    db.flush()
    db.refresh(order)
    return order


def _product(db, merchant, store, sku, fulfillment="carrier", stock=None):
    p = Product(merchant_id=merchant.id, store_id=store.id, sku=sku, name=sku, fulfillment=fulfillment)
    db.add(p)
    db.flush()
    for warehouse_id, on_hand in (stock or []):
        db.add(StockLevel(product_id=p.id, warehouse_id=warehouse_id, on_hand=on_hand, reserved=0, inbound=0))
    db.flush()
    return p


def test_review_and_reject_are_held(db):
    merchant, store, _ = _world(db)
    for decision, reason in ((RiskDecision.REVIEW, "review"), (RiskDecision.REJECT, "rejected")):
        s = ShippingService(db).on_decision(_order(db, merchant, store), merchant, decision)
        assert s.hold_reason == reason and s.next_attempt_at is None and s.status == "pending_dispatch"
        assert s.idempotency_key == str(s.id) and s.environment == "test" and s.merchant_id == merchant.id


def test_allow_without_confirmation_is_due_after_hold(db):
    merchant, store, _ = _world(db)
    order = _order(db, merchant, store)
    s = ShippingService(db).on_decision(order, merchant, RiskDecision.ALLOW)
    assert s.hold_reason is None
    delta = _aware(s.next_attempt_at) - datetime.now(timezone.utc)
    assert timedelta(minutes=14) < delta <= timedelta(minutes=15)


def test_allow_with_confirmation_waits(db):
    merchant, store, _ = _world(db, confirmation=True)
    s = ShippingService(db).on_decision(_order(db, merchant, store), merchant, RiskDecision.ALLOW)
    assert s.hold_reason == "awaiting_confirmation" and s.next_attempt_at is None


def test_confirmation_releases_and_cancel_cancels(db):
    merchant, store, _ = _world(db, confirmation=True)
    order = _order(db, merchant, store)
    s = ShippingService(db).on_decision(order, merchant, RiskDecision.ALLOW)
    apply_confirmation(db, order, channel="whatsapp", outcome="confirmed")
    assert s.hold_reason is None and s.next_attempt_at is not None
    apply_confirmation(db, order, channel="whatsapp", outcome="cancelled", update_status=False)
    assert s.status == "cancelled"


def test_unconfirmed_moves_to_no_answer_after_24h(db):
    merchant, store, _ = _world(db, confirmation=True)
    s = ShippingService(db).on_decision(_order(db, merchant, store), merchant, RiskDecision.ALLOW)
    svc = ShippingService(db)
    assert svc.expire_unconfirmed(datetime.now(timezone.utc) + timedelta(hours=23)) == 0
    assert svc.expire_unconfirmed(datetime.now(timezone.utc) + timedelta(hours=25)) == 1
    assert s.hold_reason == "no_answer" and s.next_attempt_at is None


def test_trigger_change_releases_awaiting_confirmation(db):
    merchant, store, _ = _world(db, confirmation=True)
    s = ShippingService(db).on_decision(_order(db, merchant, store), merchant, RiskDecision.ALLOW)
    ShippingSettingsService(db).update(store.id, {"dispatch_trigger": "on_allow"})
    assert ShippingService(db).expire_unconfirmed(datetime.now(timezone.utc)) == 1
    assert s.hold_reason is None and s.next_attempt_at is not None


def test_orders_before_first_link_get_no_shipment(db):
    merchant, store, _ = _world(db, link_offset=timedelta(hours=1))
    assert ShippingService(db).on_decision(_order(db, merchant, store), merchant, RiskDecision.ALLOW) is None
    merchant2, store2, _ = _world(db, linked=False)
    assert ShippingService(db).on_decision(_order(db, merchant2, store2), merchant2, RiskDecision.ALLOW) is None


def test_no_store_order_held(db):
    merchant, _, _ = _world(db)
    s = ShippingService(db).on_decision(_order(db, merchant, None), merchant, RiskDecision.ALLOW)
    assert s.hold_reason == "no_store" and s.next_attempt_at is None


def test_unmapped_and_mixed_source_holds(db):
    merchant, store, _ = _world(db)
    _product(db, merchant, store, "CAR", "carrier")
    _product(db, merchant, store, "MER", "merchant")
    s = ShippingService(db).on_decision(_order(db, merchant, store, [("NOPE", 1)]), merchant, RiskDecision.ALLOW)
    assert s.hold_reason == "unmapped_product" and s.next_attempt_at is None
    s = ShippingService(db).on_decision(_order(db, merchant, store, [("CAR", 1), ("MER", 1)]), merchant, RiskDecision.ALLOW)
    assert s.hold_reason == "mixed_source" and s.next_attempt_at is None


def test_successful_reservation_picks_warehouse_in_same_wilaya(db):
    merchant, store, acc = _world(db)
    algiers = db.query(CarrierWarehouse).filter_by(carrier_account_id=acc.id, external_id="ALG").one()
    orn = db.query(CarrierWarehouse).filter_by(carrier_account_id=acc.id, external_id="ORN").one()
    algiers.wilaya_code, orn.wilaya_code = "16", "31"
    _product(db, merchant, store, "CAR", stock=[(algiers.id, 5), (orn.id, 5)])
    s = ShippingService(db).on_decision(_order(db, merchant, store, [("CAR", 2)], wilaya="Oran"), merchant, RiskDecision.ALLOW)
    assert s.hold_reason is None and s.warehouse_id == orn.id and s.carrier_account_id == acc.id
    assert InventoryService(db).available(db.query(Product).filter_by(sku="CAR", store_id=store.id).one().id, orn.id) == 3


@pytest.mark.parametrize("policy", ["hold", "backorder", "other_warehouse", "other_warehouse_none"])
def test_out_of_stock_policies(db, policy):
    merchant, store, primary = _world(db)
    fallback = _account(db, merchant, store, created_at=datetime.now(timezone.utc) - timedelta(hours=1))
    db.add(ShippingRoute(merchant_id=merchant.id, store_id=store.id, wilaya_codes=[],
                         carrier_account_id=primary.id, fallback_carrier_account_id=fallback.id))
    fb_wh = db.query(CarrierWarehouse).filter_by(carrier_account_id=fallback.id).first()
    stock = [(fb_wh.id, 5)] if policy == "other_warehouse" else []
    _product(db, merchant, store, "CAR", stock=stock)
    ShippingSettingsService(db).update(store.id, {"out_of_stock_policy": policy.replace("_none", "")})
    s = ShippingService(db).on_decision(_order(db, merchant, store, [("CAR", 1)]), merchant, RiskDecision.ALLOW)
    if policy == "other_warehouse":
        assert s.hold_reason is None and s.carrier_account_id == fallback.id and s.meta.get("fell_back") is True
    else:
        assert s.hold_reason == "out_of_stock" and s.next_attempt_at is None
        assert bool(s.meta.get("backorder")) is (policy == "backorder")


def test_reject_records_risk_decision_outcome_not_bad(db):
    merchant, store, _ = _world(db)
    order = _order(db, merchant, store)
    svc = ShippingService(db)
    s = svc.on_decision(order, merchant, RiskDecision.REJECT)
    svc.reject(s, "key-1")
    outcome = db.query(OrderOutcome).filter_by(order_id=order.id).one()
    assert (outcome.outcome_status, outcome.reason, outcome.source) == ("cancelled", "risk_decision", "merchant")
    assert not is_bad_outcome(outcome.outcome_status, outcome.reason)
    assert s.status == "cancelled" and order.status == OrderStatus.CANCELLED


def test_dispatch_from_refused_for_review(db):
    merchant, store, acc = _world(db)
    wh = db.query(CarrierWarehouse).filter_by(carrier_account_id=acc.id).first()
    svc = ShippingService(db)
    for decision in (RiskDecision.REVIEW, RiskDecision.REJECT):
        s = svc.on_decision(_order(db, merchant, store), merchant, decision)
        with pytest.raises(ShipmentActionRefused):
            svc.dispatch_from(s, wh.id, "key")
        assert s.next_attempt_at is None
    svc.approve(s, "key")  # rejected -> approved is the only way out
    assert s.hold_reason is None and s.next_attempt_at is not None


def test_restore_reserves_like_approve(db):
    merchant, store, acc = _world(db)
    wh = db.query(CarrierWarehouse).filter_by(carrier_account_id=acc.id).first()
    p = _product(db, merchant, store, "CAR", stock=[(wh.id, 3)])
    svc = ShippingService(db)
    s = svc.on_decision(_order(db, merchant, store, [("CAR", 1)]), merchant, RiskDecision.REJECT)
    assert InventoryService(db).available(p.id, wh.id) == 3  # risk holds do not reserve
    svc.restore(s, "key")
    assert s.hold_reason is None and s.warehouse_id == wh.id
    assert InventoryService(db).available(p.id, wh.id) == 2


def test_restore_only_rejected(db):
    merchant, store, _ = _world(db)
    svc = ShippingService(db)
    s = svc.on_decision(_order(db, merchant, store), merchant, RiskDecision.REVIEW)
    with pytest.raises(ShipmentActionRefused):
        svc.restore(s, "key")
    s2 = svc.on_decision(_order(db, merchant, store), merchant, RiskDecision.REJECT)
    svc.restore(s2, "key")
    assert s2.hold_reason is None and s2.next_attempt_at is not None


def test_shipping_failure_never_breaks_order_hooks(db, monkeypatch):
    merchant, store, _ = _world(db, confirmation=True)
    order = _order(db, merchant, store)
    monkeypatch.setattr(ShippingService, "on_confirmed", lambda self, o: (_ for _ in ()).throw(RuntimeError("boom")))
    attempt = apply_confirmation(db, order, channel="whatsapp", outcome="confirmed")
    assert attempt is not None and order.status == OrderStatus.CONFIRMED


def test_stock_hold_keeps_confirmation_pending(db):
    merchant, store, acc = _world(db, confirmation=True)
    wh = db.query(CarrierWarehouse).filter_by(carrier_account_id=acc.id).first()
    p = _product(db, merchant, store, "CAR", stock=[])
    order = _order(db, merchant, store, [("CAR", 1)])
    svc = ShippingService(db)
    s = svc.on_decision(order, merchant, RiskDecision.ALLOW)
    assert s.hold_reason == "out_of_stock" and s.meta["needs_confirmation"] is True
    # stock arrives, still unconfirmed: back to awaiting_confirmation, never due
    db.add(StockLevel(product_id=p.id, warehouse_id=wh.id, on_hand=3, reserved=0, inbound=0))
    db.flush()
    svc.allocate_and_reserve(s)
    assert s.hold_reason == "awaiting_confirmation" and s.next_attempt_at is None


def test_confirmation_keeps_stock_hold_and_clears_flag(db):
    merchant, store, _ = _world(db, confirmation=True)
    _product(db, merchant, store, "CAR", stock=[])
    order = _order(db, merchant, store, [("CAR", 1)])
    s = ShippingService(db).on_decision(order, merchant, RiskDecision.ALLOW)
    apply_confirmation(db, order, channel="whatsapp", outcome="confirmed")
    assert s.hold_reason == "out_of_stock" and s.next_attempt_at is None
    assert not (s.meta or {}).get("needs_confirmation")


def test_timeout_with_stock_hold_flags_no_answer_only(db):
    merchant, store, _ = _world(db, confirmation=True)
    _product(db, merchant, store, "CAR", stock=[])
    s = ShippingService(db).on_decision(_order(db, merchant, store, [("CAR", 1)]), merchant, RiskDecision.ALLOW)
    assert ShippingService(db).expire_unconfirmed(datetime.now(timezone.utc) + timedelta(hours=25)) == 1
    assert s.hold_reason == "out_of_stock" and s.meta["no_answer"] is True


def test_reject_survives_existing_outcome(db, monkeypatch):
    from app.repositories.order_outcome_repository import OrderOutcomeRepository
    from app.models.audit_log import AuditLog
    merchant, store, _ = _world(db)
    order = _order(db, merchant, store)
    svc = ShippingService(db)
    s = svc.on_decision(order, merchant, RiskDecision.REVIEW)
    db.add(OrderOutcome(order_id=order.id, outcome_status="returned", source="api",
                        occurred_at=datetime.now(timezone.utc)))
    db.flush()
    # simulate the race: pre-check misses, the unique constraint catches it at insert
    monkeypatch.setattr(OrderOutcomeRepository, "get_by_order_id", lambda self, oid: None)
    svc.reject(s, "key")
    assert s.status == "cancelled"
    audit = db.query(AuditLog).filter_by(action="shipment.reject", resource_id=str(s.id)).one()
    assert audit.metadata_json["outcome_recorded"] is False


def test_reject_reasons_and_refusals(db):
    merchant, store, _ = _world(db, confirmation=True)
    svc = ShippingService(db)
    waiting = svc.on_decision(_order(db, merchant, store), merchant, RiskDecision.ALLOW)
    with pytest.raises(ShipmentActionRefused):
        svc.reject(waiting, "key")
    waiting.hold_reason = "no_answer"
    order = db.get(Order, waiting.order_id)
    svc.reject(waiting, "key")
    outcome = db.query(OrderOutcome).filter_by(order_id=order.id).one()
    assert outcome.reason == "unreachable" and is_bad_outcome("cancelled", "unreachable")


def test_storeless_orders_need_a_merchant_carrier_account(db):
    merchant, _, _ = _world(db, linked=False)
    assert ShippingService(db).on_decision(_order(db, merchant, None), merchant, RiskDecision.ALLOW) is None
    merchant2, _, _ = _world(db)
    s = ShippingService(db).on_decision(_order(db, merchant2, None), merchant2, RiskDecision.ALLOW)
    assert s.hold_reason == "no_store"


def test_cancel_accepted_without_cancel_capability_cancels_locally(db):
    from app.models.notification import Notification
    merchant, store, acc = _world(db)
    order = _order(db, merchant, store)
    s = ShippingService(db).on_decision(order, merchant, RiskDecision.ALLOW)
    s.status, s.tracking_number = "accepted", None
    ShippingService(db).on_cancelled(order)
    assert s.status == "cancelled"
    assert db.query(Notification).filter_by(resource_id=str(s.id),
                                            notification_type="shipment.cancel_at_carrier_manually").count() == 1


# ---- API-level hook tests -------------------------------------------------
from fastapi.testclient import TestClient  # noqa: E402
from app.main import app  # noqa: E402
from app.models.whatsapp_message import WhatsAppMessage  # noqa: E402
from app.services.api_key_service import ApiKeyService  # noqa: E402

client = TestClient(app)


def _api_world(confirmation=False):
    with SessionLocal() as db:
        merchant, store, _ = _world(db, confirmation=confirmation)
        _, raw = ApiKeyService(db).create_key(merchant=merchant, name="k", environment="test",
                                              scopes=["orders:read", "orders:write"])
        db.commit()
        return merchant.id, store.id, {"Authorization": f"Bearer {raw}"}


def _post_order(headers):
    body = {"external_order_id": f"API-{uuid4()}", "first_name": "Amina", "last_name": "Benali",
            "phone": f"0661{uuid4().int % 10**6:06d}", "wilaya": "Oran", "commune": "Bir El Djir",
            "address": "12 Rue Test", "total_amount": "4500.00", "currency": "DZD"}
    r = client.post("/api/v1/orders", json=body, headers=headers)
    assert r.status_code == 201, r.text
    return r.json()


def test_order_creation_creates_shipment():
    merchant_id, store_id, headers = _api_world()
    body = _post_order(headers)
    with SessionLocal() as db:
        shipments = db.query(Shipment).filter_by(order_id=UUID(body["order_id"])).all()
        assert len(shipments) == 1 and shipments[0].store_id == store_id


def test_shipping_hook_failure_does_not_affect_order(monkeypatch):
    merchant_id, store_id, headers = _api_world(confirmation=True)
    ok = _post_order(headers)

    def boom(self, order, merchant, decision):
        self.db.add(Shipment(merchant_id=order.merchant_id, order_id=order.id, environment="test",
                             idempotency_key=str(uuid4())))
        self.db.flush()
        raise RuntimeError("boom")

    monkeypatch.setattr(ShippingService, "on_decision", boom)
    body = _post_order(headers)
    assert body["risk"].keys() == ok["risk"].keys() and body["risk"]["decision"] == ok["risk"]["decision"]
    with SessionLocal() as db:
        assert db.query(Shipment).filter_by(order_id=UUID(body["order_id"])).count() == 0
        assert db.query(WhatsAppMessage).filter_by(order_id=UUID(body["order_id"])).count() == 1


def test_reject_out_of_stock_records_non_bad_reason(db):
    merchant, store, _ = _world(db)
    order = _order(db, merchant, store)
    svc = ShippingService(db)
    s = svc.on_decision(order, merchant, RiskDecision.REVIEW)
    s.hold_reason = "out_of_stock"
    svc.reject(s, "key-1")
    outcome = db.query(OrderOutcome).filter_by(order_id=order.id).one()
    assert (outcome.outcome_status, outcome.reason) == ("cancelled", "out_of_stock")
    assert not is_bad_outcome(outcome.outcome_status, outcome.reason)


def test_approve_allowed_for_no_answer_and_unlinked_products(db):
    merchant, store, _ = _world(db)
    svc = ShippingService(db)
    s = svc.on_decision(_order(db, merchant, store), merchant, RiskDecision.REVIEW)
    s.hold_reason = "no_answer"; s.meta = {"needs_confirmation": True, "no_answer": True}
    svc.approve(s, "key")
    assert s.hold_reason is None and not (s.meta or {}).get("needs_confirmation") and not (s.meta or {}).get("no_answer")
    s2 = svc.on_decision(_order(db, merchant, store), merchant, RiskDecision.REVIEW)
    s2.hold_reason = "mixed_source"
    with pytest.raises(ShipmentActionRefused):
        svc.approve(s2, "key")


def test_without_a_catalogue_unlinked_products_ship_untracked_automatically(db):
    """A merchant who does not use Ordium's inventory must not have every order held."""
    merchant, store, account = _world(db)
    svc = ShippingService(db)
    s = svc.on_decision(_order(db, merchant, store, [("ANY-SKU", 2)]), merchant, RiskDecision.ALLOW)
    assert s.hold_reason is None and s.next_attempt_at is not None
    assert s.fulfillment == "merchant" and s.meta.get("stock") == "untracked" and s.allocations == []
    assert s.carrier_account_id == account.id


def test_accepting_an_unlinked_product_ships_untracked_and_is_not_held_again(db):
    merchant, store, _ = _world(db)
    _product(db, merchant, store, "CATALOGUE-1", "merchant")  # the store uses the inventory
    svc = ShippingService(db)
    s = svc.on_decision(_order(db, merchant, store, [("NOPE", 1)]), merchant, RiskDecision.ALLOW)
    assert s.hold_reason == "unmapped_product"
    svc.approve(s, "key")
    assert s.hold_reason is None and s.next_attempt_at is not None
    assert s.fulfillment == "merchant" and s.warehouse_id is None
    assert (s.meta or {}).get("stock") == "untracked" and (s.meta or {}).get("merchant_approved")
    # Stock checks at dispatch (or a store re-evaluation) never put it back on hold.
    svc.allocate_and_reserve(s)
    assert s.hold_reason is None


def test_review_and_reject_held_even_without_carrier(db):
    merchant, store, _ = _world(db, linked=False)
    for decision, reason in ((RiskDecision.REVIEW, "review"), (RiskDecision.REJECT, "rejected")):
        s = ShippingService(db).on_decision(_order(db, merchant, store), merchant, decision)
        assert s is not None and s.hold_reason == reason
    s = ShippingService(db).on_decision(_order(db, merchant, None), merchant, RiskDecision.REVIEW)
    assert s is not None and s.hold_reason == "review"


def test_backfill_gives_review_orders_without_shipment_a_hold(db):
    from app.models.risk_assessment import RiskAssessment
    merchant, store, _ = _world(db, linked=False)
    order = _order(db, merchant, store)
    db.add(RiskAssessment(order_id=order.id, score=70, decision=RiskDecision.REVIEW,
                          model_version="t", rules_version="t"))
    db.flush()
    svc = ShippingService(db)
    assert svc.backfill_decision_holds(merchant.id, "test", store.id) == 1
    assert svc.backfill_decision_holds(merchant.id, "test", store.id) == 0  # idempotent
    assert svc.active_shipment(order.id).hold_reason == "review"
