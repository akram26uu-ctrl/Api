from datetime import datetime, timezone
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient

from app.db.database import SessionLocal
from app.main import app
from app.models.carrier_account import CarrierAccount
from app.models.carrier_warehouse import CarrierWarehouse
from app.models.enums import MerchantStatus, OrderStatus
from app.models.merchant import Merchant
from app.models.order import Order
from app.models.order_item import OrderItem
from app.models.product import Product, StockDeposit, StockLevel, StockMovement
from app.models.shipment import Shipment
from app.models.store import Store
from app.services.api_key_service import ApiKeyService
from app.services.inventory_service import InsufficientStock, InventoryService

client = TestClient(app)
SCOPES = ("shipping:read", "shipping:write", "inventory:read", "inventory:write")


def _setup(environment="test", unbound=False):
    with SessionLocal() as db:
        merchant = Merchant(name="Inv", email=f"inv-{uuid4()}@ordium.local", status=MerchantStatus.ACTIVE,
                            is_shadow_mode_enabled=False)
        db.add(merchant)
        db.flush()
        store = Store(merchant_id=merchant.id, name="S", slug=f"s-{uuid4().hex[:8]}")
        db.add(store)
        db.flush()
        key, raw = ApiKeyService(db).create_key(merchant=merchant, name="k", environment=environment, scopes=list(SCOPES))
        if unbound:
            key.store_id = None
        db.commit()
        return merchant.id, store.id, {"Authorization": f"Bearer {raw}"}


@pytest.fixture
def ctx():
    merchant_id, store_id, headers = _setup()
    with SessionLocal() as db:
        yield db, merchant_id, store_id, headers
        db.rollback()


def _product(db, merchant_id, store_id, sku="SNK-BLK-42", fulfillment="carrier", on_hand=None, warehouse_id=None):
    p = Product(merchant_id=merchant_id, store_id=store_id, sku=sku, name=sku, fulfillment=fulfillment)
    db.add(p)
    db.flush()
    if on_hand is not None:
        db.add(StockLevel(product_id=p.id, warehouse_id=warehouse_id, on_hand=on_hand, reserved=0, inbound=0))
        db.flush()
    return p


def _shipment(db, merchant_id, store_id, environment="test"):
    order = Order(merchant_id=merchant_id, store_id=store_id, external_order_id=f"o-{uuid4()}",
                  status=OrderStatus.PENDING, total_amount=100, currency="DZD", first_name="A", last_name="B",
                  environment=environment, data_origin="real")
    db.add(order)
    db.flush()
    s = Shipment(merchant_id=merchant_id, store_id=store_id, order_id=order.id, environment=environment,
                 idempotency_key=str(uuid4()))
    db.add(s)
    db.flush()
    return s, order


def _account(db, merchant_id, store_id):
    acc = CarrierAccount(merchant_id=merchant_id, store_id=store_id, environment="test", carrier_code="sandbox",
                         display_name="sb", status="active")
    db.add(acc)
    db.flush()
    for ext in ("ORN", "ALG"):
        db.add(CarrierWarehouse(carrier_account_id=acc.id, external_id=ext, name=ext))
    db.flush()
    return acc


def test_sku_match_is_case_and_space_insensitive(ctx):
    db, merchant_id, store_id, _ = ctx
    p = _product(db, merchant_id, store_id, "SNK-BLK-42")
    item = OrderItem(sku=" snk-blk-42 ", product_name="x", quantity=1, unit_price=Decimal("1"))
    other = OrderItem(sku="nope", product_name="y", quantity=1, unit_price=Decimal("1"))
    matched, unmatched = InventoryService(db).match_items(store_id, [item, other])
    assert matched == [(item, p)] and unmatched == [other]
    assert InventoryService.normalize_sku("  A   b ") == "a b"
    assert InventoryService.normalize_sku("   ") is None and InventoryService.normalize_sku(None) is None


def test_reserve_then_release_restores_available(ctx):
    db, merchant_id, store_id, _ = ctx
    p = _product(db, merchant_id, store_id, on_hand=5)
    s, _ = _shipment(db, merchant_id, store_id, "live")
    svc = InventoryService(db)
    svc.reserve(s, [(p, None, 2)])
    assert svc.available(p.id, None) == 3
    assert s.allocations == [{"product_id": str(p.id), "warehouse_id": None, "quantity": 2}]
    svc.release(s)
    assert svc.available(p.id, None) == 5


def test_reserve_beyond_available_raises(ctx):
    db, merchant_id, store_id, _ = ctx
    p = _product(db, merchant_id, store_id, on_hand=1)
    s, _ = _shipment(db, merchant_id, store_id, "live")
    with pytest.raises(InsufficientStock):
        InventoryService(db).reserve(s, [(p, None, 2)])
    assert InventoryService(db).available(p.id, None) == 1


def test_consume_and_restock_write_movements(ctx):
    db, merchant_id, store_id, _ = ctx
    p = _product(db, merchant_id, store_id, on_hand=5)
    s, _ = _shipment(db, merchant_id, store_id, "live")
    svc = InventoryService(db)
    svc.reserve(s, [(p, None, 1)])
    svc.consume(s)
    level = db.query(StockLevel).filter_by(product_id=p.id).one()
    assert (level.on_hand, level.reserved) == (4, 0)
    svc.restock(s)
    db.refresh(level)
    assert level.on_hand == 5
    moves = db.query(StockMovement).filter_by(shipment_id=s.id).order_by(StockMovement.occurred_at, StockMovement.delta).all()
    assert sorted(m.delta for m in moves) == [-1, 1]
    assert {m.reason for m in moves} == {"shipment", "return"}


def test_import_carrier_stock_creates_products_and_links(ctx):
    db, merchant_id, store_id, _ = ctx
    acc = _account(db, merchant_id, store_id)
    from app.services.carriers.registry import get_adapter
    stock = get_adapter("sandbox", {"api_token": "test_abc"}, "test").list_stock()
    svc = InventoryService(db)
    svc.import_carrier_stock(acc, stock)
    products = db.query(Product).filter_by(store_id=store_id).all()
    assert len(products) == 3 and all(p.fulfillment == "carrier" for p in products)
    assert db.query(StockMovement).join(Product, Product.id == StockMovement.product_id).filter(Product.store_id == store_id, StockMovement.reason == "sync").count() == 3
    svc.import_carrier_stock(acc, stock)  # idempotent
    assert db.query(Product).filter_by(store_id=store_id).count() == 3
    assert db.query(StockMovement).join(Product, Product.id == StockMovement.product_id).filter(Product.store_id == store_id, StockMovement.reason == "sync").count() == 3


def test_deposit_received_increases_on_hand(ctx):
    db, merchant_id, store_id, _ = ctx
    acc = _account(db, merchant_id, store_id)
    wh = db.query(CarrierWarehouse).filter_by(carrier_account_id=acc.id, external_id="ORN").one()
    p = _product(db, merchant_id, store_id, "ABC-1", on_hand=2, warehouse_id=wh.id)
    dep = StockDeposit(merchant_id=merchant_id, carrier_account_id=acc.id, warehouse_id=wh.id, reference="D1",
                       status="counting", lines=[{"sku": " abc-1", "quantity": 10}])
    db.add(dep)
    db.flush()
    InventoryService(db).receive_deposit(dep)
    assert dep.status == "received"
    assert db.query(StockLevel).filter_by(product_id=p.id).one().on_hand == 12
    assert db.query(StockMovement).filter_by(deposit_id=dep.id, reason="deposit").one().delta == 10


def test_stock_increase_hook_called(ctx, monkeypatch):
    db, merchant_id, store_id, _ = ctx
    from app.services import inventory_service
    seen = []
    monkeypatch.setattr(inventory_service, "on_stock_increased", lambda ids, _db: seen.append(set(ids)))
    acc = _account(db, merchant_id, store_id)
    p = _product(db, merchant_id, store_id, "ABC-1")
    wh = db.query(CarrierWarehouse).filter_by(carrier_account_id=acc.id).first()
    dep = StockDeposit(merchant_id=merchant_id, carrier_account_id=acc.id, warehouse_id=wh.id, reference="D1",
                       status="counting", lines=[{"sku": "ABC-1", "quantity": 3}])
    db.add(dep)
    db.flush()
    InventoryService(db).receive_deposit(dep)
    assert seen == [{p.id}]


def test_stock_status_values(ctx):
    db, merchant_id, store_id, h = ctx
    wh_acc = _account(db, merchant_id, store_id)
    wh = db.query(CarrierWarehouse).filter_by(carrier_account_id=wh_acc.id, external_id="ORN").one()
    ok = _product(db, merchant_id, store_id, "OK", on_hand=100, warehouse_id=wh.id)
    out = _product(db, merchant_id, store_id, "OUT", on_hand=0, warehouse_id=wh.id)
    low = _product(db, merchant_id, store_id, "LOW", on_hand=10, warehouse_id=wh.id)
    mer = _product(db, merchant_id, store_id, "MER", fulfillment="merchant", on_hand=3)
    unm = _product(db, merchant_id, store_id, "UNM")
    from app.models.product import ProductCarrierLink
    for p in (ok, out, low):
        db.add(ProductCarrierLink(product_id=p.id, carrier_account_id=wh_acc.id, external_product_id=p.sku))
    # LOW sells 14/day over the last 14 days -> 10 units last < 5 days
    order = Order(merchant_id=merchant_id, store_id=store_id, external_order_id=f"o-{uuid4()}",
                  status=OrderStatus.SHIPPED, total_amount=1, currency="DZD", first_name="A", last_name="B",
                  environment="test", data_origin="real")
    order.items.append(OrderItem(sku="low", product_name="LOW", quantity=140, unit_price=Decimal("1")))
    db.add(order)
    db.commit()
    svc = InventoryService(db)
    # TEST sales and TEST carrier stock are evaluated in the TEST environment.
    assert svc.is_low(low, environment="test") is True and svc.is_low(ok, environment="test") is False
    r = client.get(f"/api/v1/inventory/stock?store_id={store_id}", headers=h)
    assert r.status_code == 200, r.text
    by = {row["sku"]: row for row in r.json()}
    assert by["OK"]["status"] == "ok" and by["OUT"]["status"] == "out" and by["LOW"]["status"] == "low"
    assert by["MER"]["status"] == "merchant" and by["UNM"]["status"] == "unmapped"
    assert by["OK"]["total_on_hand"] == 100 and by["OK"]["locations"][0]["on_hand"] == 100


def test_inventory_isolated_by_store():
    merchant_id, store_id, h = _setup()
    with SessionLocal() as db:
        other = Store(merchant_id=merchant_id, name="S2", slug=f"s-{uuid4().hex[:8]}")
        db.add(other)
        db.flush()
        _product(db, merchant_id, other.id, "ONLY-OTHER", on_hand=4)
        _product(db, merchant_id, store_id, "ONLY-MINE", on_hand=4)
        other_id = other.id
        db.commit()
    mine = client.get(f"/api/v1/inventory/products?store_id={store_id}", headers=h).json()
    assert [p["sku"] for p in mine] == ["ONLY-MINE"]
    _, _, h2 = _setup()
    assert client.get("/api/v1/inventory/products", headers=h2).json() == []
    assert client.get("/api/v1/inventory/stock", headers=h2).json() == []


def test_products_api_and_store_required():
    _, store_id, h = _setup()
    r = client.post(f"/api/v1/inventory/products?store_id={store_id}", json={"sku": "A-1", "name": "A"}, headers=h)
    assert r.status_code == 201, r.text
    pid = r.json()["id"]
    dup = client.post(f"/api/v1/inventory/products?store_id={store_id}", json={"sku": " a-1", "name": "A"}, headers=h)
    assert dup.status_code == 409
    u = client.put(f"/api/v1/inventory/products/{pid}?store_id={store_id}",
                   json={"name": "B", "fulfillment": "carrier", "weight_grams": 300}, headers=h)
    assert u.status_code == 200 and u.json()["fulfillment"] == "carrier" and u.json()["weight_grams"] == 300
    _, _, unbound = _setup(unbound=True)
    r = client.post("/api/v1/inventory/products", json={"sku": "A-1", "name": "A"}, headers=unbound)
    assert r.status_code == 422 and r.json()["detail"] == "store_id_required"


def test_deposits_api_and_movements_and_refresh():
    _, store_id, h = _setup()
    acc = client.post(f"/api/v1/shipping/carriers?store_id={store_id}", headers=h, json={
        "carrier_code": "sandbox", "display_name": "x", "credentials": {"api_token": "test_abc"}}).json()
    assert "id" in acc, acc
    stock = client.get(f"/api/v1/inventory/stock?store_id={store_id}", headers=h).json()
    assert len(stock) == 3
    assert client.get(f"/api/v1/inventory/stock?store_id={store_id}&refresh=1", headers=h).status_code == 200
    mv = client.get(f"/api/v1/inventory/movements?store_id={store_id}", headers=h).json()
    assert mv["pagination"]["total"] == 3 and mv["data"][0]["reason"] == "sync"
    no_wh = client.post(f"/api/v1/inventory/deposits?store_id={store_id}", headers=h, json={
        "carrier_account_id": acc["id"], "reference": "R0", "lines": [{"sku": "SNK-BLK-41", "quantity": 5}]})
    assert no_wh.status_code == 422 and no_wh.json()["detail"] == "warehouse_required"
    whs = client.get(f"/api/v1/shipping/carriers/{acc['id']}/warehouses?store_id={store_id}", headers=h).json()
    orn = [w for w in whs if w["external_id"] == "ORN"][0]["id"]
    d = client.post(f"/api/v1/inventory/deposits?store_id={store_id}", headers=h, json={
        "carrier_account_id": acc["id"], "warehouse_id": orn, "reference": "R1",
        "lines": [{"sku": "SNK-BLK-41", "quantity": 5}]})
    assert d.status_code == 201, d.text
    did = d.json()["id"]
    assert client.post(f"/api/v1/inventory/deposits/{did}/status?store_id={store_id}", headers=h,
                       json={"status": "received"}).json()["status"] == "received"
    again = client.post(f"/api/v1/inventory/deposits/{did}/status?store_id={store_id}", headers=h,
                        json={"status": "counting"})
    assert again.status_code == 409
    row = [s for s in client.get(f"/api/v1/inventory/stock?store_id={store_id}", headers=h).json()
           if s["sku"] == "SNK-BLK-41"][0]
    assert row["total_on_hand"] == 30
    assert len(client.get(f"/api/v1/inventory/deposits?store_id={store_id}", headers=h).json()) == 1


def test_unmapped_products_endpoint():
    merchant_id, store_id, h = _setup()
    with SessionLocal() as db:
        s, order = _shipment(db, merchant_id, store_id)
        s.hold_reason = "unmapped_product"
        order.items.append(OrderItem(sku=" Zed-1 ", product_name="Zed", quantity=1, unit_price=Decimal("1")))
        db.commit()
    r = client.get(f"/api/v1/inventory/products/unmapped?store_id={store_id}", headers=h)
    assert r.status_code == 200 and r.json() == [{"sku": "zed-1", "display_sku": "Zed-1", "name": "Zed"}]


def _level_of(db, p):
    db.expire_all()
    lv = db.query(StockLevel).filter_by(product_id=p.id).one()
    return lv.on_hand, lv.reserved


def test_allocation_operations_are_idempotent(ctx):
    from app.services.inventory_service import AlreadyAllocated
    db, merchant_id, store_id, _ = ctx
    p = _product(db, merchant_id, store_id, on_hand=10)
    s1, _ = _shipment(db, merchant_id, store_id, "live")
    s2, _ = _shipment(db, merchant_id, store_id, "live")
    svc = InventoryService(db)
    svc.reserve(s1, [(p, None, 2)])
    svc.reserve(s2, [(p, None, 3)])
    with pytest.raises(AlreadyAllocated):
        svc.reserve(s1, [(p, None, 1)])
    svc.release(s1)
    svc.release(s1)  # double release must not free s2's reservation
    assert _level_of(db, p) == (10, 3)
    svc.consume(s1)  # after release: no-op
    assert _level_of(db, p) == (10, 3)
    svc.consume(s2)
    svc.consume(s2)
    assert _level_of(db, p) == (7, 0)
    svc.restock(s1)  # never consumed: no-op
    assert _level_of(db, p) == (7, 0)
    svc.restock(s2)
    svc.restock(s2)
    assert _level_of(db, p) == (10, 0)
    assert db.query(StockMovement).filter_by(shipment_id=s2.id).count() == 2


def test_second_receive_adds_nothing(ctx):
    db, merchant_id, store_id, _ = ctx
    acc = _account(db, merchant_id, store_id)
    wh = db.query(CarrierWarehouse).filter_by(carrier_account_id=acc.id).first()
    p = _product(db, merchant_id, store_id, "ABC-1", on_hand=0, warehouse_id=wh.id)
    dep = StockDeposit(merchant_id=merchant_id, carrier_account_id=acc.id, warehouse_id=wh.id, reference="D",
                       status="counting", lines=[{"sku": "ABC-1", "quantity": 4}])
    db.add(dep)
    db.flush()
    svc = InventoryService(db)
    svc.receive_deposit(dep)
    svc.receive_deposit(dep)
    assert _level_of(db, p) == (4, 0)
    assert db.query(StockMovement).filter_by(deposit_id=dep.id).count() == 1


def test_stock_import_errors_are_recorded(ctx):
    from app.services.carriers.base import CarrierError
    db, merchant_id, store_id, _ = ctx
    acc = _account(db, merchant_id, store_id)

    class Broken:
        def list_stock(self):
            raise CarrierError("boom")

    InventoryService(db).import_for_account(acc, Broken())
    assert acc.last_error == "boom" and acc.status == "active"
    acc.last_error = None
    InventoryService(db).refresh_store(store_id, "test", lambda a: Broken())
    assert acc.last_error == "boom" and acc.status == "active"


# ---- regression tests -------------------------------------------------------
def _info(ext, sku, wh="ORN", on_hand=5, name="N"):
    from app.services.carriers.base import StockInfo
    return StockInfo(ext, sku, name, wh, on_hand)


def test_import_adopts_carrier_id_for_product_linked_under_other_id(ctx):
    """F1: a manual link (external id = SKU) is updated, not duplicated, across warehouses."""
    from app.models.product import ProductCarrierLink
    db, merchant_id, store_id, _ = ctx
    acc = _account(db, merchant_id, store_id)
    p = _product(db, merchant_id, store_id, "SNK-BLK-42")
    db.add(ProductCarrierLink(product_id=p.id, carrier_account_id=acc.id, external_product_id="SNK-BLK-42"))
    db.flush()
    svc = InventoryService(db)
    svc.import_carrier_stock(acc, [_info("P2", "snk-blk-42", "ORN", 12), _info("P2", "SNK-BLK-42", "ALG", 3)])
    links = db.query(ProductCarrierLink).filter_by(carrier_account_id=acc.id).all()
    assert [(l.product_id, l.external_product_id) for l in links] == [(p.id, "P2")]
    assert sorted(l.on_hand for l in db.query(StockLevel).filter_by(product_id=p.id)) == [3, 12]
    svc.import_carrier_stock(acc, [_info("P2", "SNK-BLK-42", "ORN", 12)])  # idempotent
    assert db.query(ProductCarrierLink).filter_by(carrier_account_id=acc.id).count() == 1


def test_import_without_sku_reuses_product_keyed_by_external_id(ctx):
    """F2: a SKU-less carrier item matches an existing product whose SKU is the carrier id."""
    db, merchant_id, store_id, _ = ctx
    acc = _account(db, merchant_id, store_id)
    p = _product(db, merchant_id, store_id, "p9")
    svc = InventoryService(db)
    svc.import_carrier_stock(acc, [_info("P9", "", "ORN", 4), _info("P9", "", "ALG", 1)])
    assert [x.id for x in db.query(Product).filter_by(store_id=store_id)] == [p.id]
    assert sorted(l.on_hand for l in db.query(StockLevel).filter_by(product_id=p.id)) == [1, 4]
    svc.import_carrier_stock(acc, [_info("Q1", None, "ORN", 2), _info("Q1", None, "ALG", 2)])
    assert db.query(Product).filter_by(store_id=store_id, sku="Q1").count() == 1


def test_stock_refresh_without_store_refreshes_all_stores():
    """F4: refresh=1 with no store selected syncs every store of the merchant."""
    _, store_id, h = _setup(unbound=True)
    acc = client.post(f"/api/v1/shipping/carriers?store_id={store_id}", headers=h, json={
        "carrier_code": "sandbox", "display_name": "x", "credentials": {"api_token": "test_abc"}}).json()
    assert "id" in acc, acc
    with SessionLocal() as db:  # carrier stock drifted since the initial import
        level = db.query(StockLevel).join(Product, Product.id == StockLevel.product_id).filter(
            Product.store_id == store_id, Product.sku == "SNK-BLK-41").one()
        level.on_hand = 1
        db.commit()
    r = client.get("/api/v1/inventory/stock?refresh=1", headers=h)
    assert r.status_code == 200, r.text
    assert {row["sku"]: row for row in r.json()}["SNK-BLK-41"]["total_on_hand"] == 25


def test_stock_inbound_from_pending_deposits(ctx):
    """F5: deposits not yet received show as inbound, per warehouse."""
    db, merchant_id, store_id, h = ctx
    acc = _account(db, merchant_id, store_id)
    orn = db.query(CarrierWarehouse).filter_by(carrier_account_id=acc.id, external_id="ORN").one()
    alg = db.query(CarrierWarehouse).filter_by(carrier_account_id=acc.id, external_id="ALG").one()
    _product(db, merchant_id, store_id, "INB-1", on_hand=2, warehouse_id=orn.id)
    for status, wh, qty in (("in_transit", orn, 5), ("counting", alg, 3), ("received", orn, 100)):
        db.add(StockDeposit(merchant_id=merchant_id, carrier_account_id=acc.id, warehouse_id=wh.id,
                            reference=status, status=status, lines=[{"sku": " inb-1 ", "quantity": qty}]))
    db.commit()
    rows = client.get(f"/api/v1/inventory/stock?store_id={store_id}", headers=h).json()
    row = [r for r in rows if r["sku"] == "INB-1"][0]
    assert row["total_inbound"] == 8 and row["total_on_hand"] == 2
    locs = {l["warehouse_name"]: l for l in row["locations"]}
    assert (locs["ORN"]["on_hand"], locs["ORN"]["inbound"]) == (2, 5)
    assert (locs["ALG"]["on_hand"], locs["ALG"]["reserved"], locs["ALG"]["inbound"]) == (0, 0, 3)


def test_carrier_stock_without_link_is_not_unmapped(ctx):
    """F6: carrier stock rows (e.g. a received deposit) make a product shippable without a link."""
    db, merchant_id, store_id, h = ctx
    acc = _account(db, merchant_id, store_id)
    wh = db.query(CarrierWarehouse).filter_by(carrier_account_id=acc.id, external_id="ORN").one()
    _product(db, merchant_id, store_id, "DEP-1", on_hand=7, warehouse_id=wh.id)
    _product(db, merchant_id, store_id, "BARE-1")
    _product(db, merchant_id, store_id, "OWN-1", on_hand=4)  # merchant-location stock only
    db.commit()
    by = {r["sku"]: r for r in client.get(f"/api/v1/inventory/stock?store_id={store_id}", headers=h).json()}
    assert by["DEP-1"]["status"] == "ok"
    assert by["BARE-1"]["status"] == "unmapped" and by["OWN-1"]["status"] == "unmapped"


def test_unmapped_products_checked_per_store():
    """F8: a SKU known in store A is still unmapped in store B."""
    merchant_id, store_a, h = _setup(unbound=True)
    with SessionLocal() as db:
        store_b = Store(merchant_id=merchant_id, name="B", slug=f"s-{uuid4().hex[:8]}")
        db.add(store_b)
        db.flush()
        _product(db, merchant_id, store_a, "ZED-1")
        s, order = _shipment(db, merchant_id, store_b.id)
        s.hold_reason = "unmapped_product"
        order.items.append(OrderItem(sku="zed-1", product_name="Zed", quantity=1, unit_price=Decimal("1")))
        s2, order2 = _shipment(db, merchant_id, store_a)
        s2.hold_reason = "unmapped_product"
        order2.items.append(OrderItem(sku="ZED-1", product_name="Zed", quantity=1, unit_price=Decimal("1")))
        db.commit()
    r = client.get("/api/v1/inventory/products/unmapped", headers=h)
    assert r.status_code == 200 and r.json() == [{"sku": "zed-1", "display_sku": "zed-1", "name": "Zed"}]


def test_product_list_includes_carrier_links_and_linking_clears_unmapped():
    import tests.test_shipments_api as sa
    from app.models.product import Product
    w = sa._world(scopes=("inventory:read", "inventory:write", "shipping:read"))
    with SessionLocal() as db:
        p = Product(merchant_id=w["merchant"], store_id=w["store"], sku="CAR-1", name="Box", fulfillment="carrier")
        db.add(p)
        db.commit()
        pid = str(p.id)
    stock = sa.client.get("/api/v1/inventory/stock", headers=w["h"]).json()
    assert next(r for r in stock if r["product_id"] == pid)["status"] == "unmapped"
    listed = sa.client.get("/api/v1/inventory/products", headers=w["h"]).json()
    assert next(x for x in listed if x["id"] == pid)["links"] == []
    r = sa.client.post(f"/api/v1/inventory/products/{pid}/links", headers=w["h"],
                       json={"carrier_account_id": str(w["account"]), "external_product_id": "CAR-1"})
    assert r.status_code == 201, r.text
    listed = sa.client.get("/api/v1/inventory/products", headers=w["h"]).json()
    assert next(x for x in listed if x["id"] == pid)["links"] == [
        {"carrier_account_id": str(w["account"]), "external_product_id": "CAR-1"}]
    stock = sa.client.get("/api/v1/inventory/stock", headers=w["h"]).json()
    assert next(r for r in stock if r["product_id"] == pid)["status"] != "unmapped"
