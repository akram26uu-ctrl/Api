from uuid import UUID
from decimal import Decimal

from app.db.database import SessionLocal
from app.models.order_item import OrderItem
from app.models.product import Product, ProductCarrierLink, StockLevel, StockMovement
from tests.test_inventory import _account, _product, _setup, _shipment, client, ctx  # noqa: F401

B = "/api/v1/inventory"


def _mk(sku="P-1", **kw):
    merchant_id, store_id, h = _setup()
    with SessionLocal() as db:
        p = _product(db, merchant_id, store_id, sku, fulfillment="merchant", **kw)
        pid = p.id
        db.commit()
    return merchant_id, store_id, h, pid


def _level(pid):
    with SessionLocal() as db:
        lv = db.query(StockLevel).filter_by(product_id=pid, warehouse_id=None).first()
        return None if lv is None else (lv.on_hand, lv.reserved)


def _moves(pid):
    with SessionLocal() as db:
        return sorted((m.delta, m.reason) for m in db.query(StockMovement).filter_by(product_id=pid))


def test_set_stock_creates_level_and_adjustment():
    _, store_id, h, pid = _mk()
    r = client.put(f"{B}/products/{pid}/stock?store_id={store_id}", json={"quantity": 7}, headers=h)
    assert r.status_code == 200, r.text
    assert r.json() == {"product_id": str(pid), "tracked": True, "on_hand": 7, "reserved": 0}
    assert _level(pid) == (7, 0) and _moves(pid) == [(7, "adjustment")]
    client.put(f"{B}/products/{pid}/stock?store_id={store_id}", json={"quantity": 7}, headers=h)
    assert _moves(pid) == [(7, "adjustment")]  # no delta, no movement
    client.put(f"{B}/products/{pid}/stock?store_id={store_id}", json={"quantity": 2}, headers=h)
    assert _level(pid) == (2, 0) and _moves(pid) == [(-5, "adjustment"), (7, "adjustment")]
    assert client.put(f"{B}/products/{pid}/stock?store_id={store_id}", json={}, headers=h).status_code == 422
    assert client.put(f"{B}/products/{pid}/stock?store_id={store_id}", json={"quantity": -1}, headers=h).status_code == 422


def test_set_stock_below_reserved_and_untrack():
    _, store_id, h, pid = _mk(on_hand=5)
    with SessionLocal() as db:
        db.query(StockLevel).filter_by(product_id=pid).one().reserved = 3
        db.commit()
    r = client.put(f"{B}/products/{pid}/stock?store_id={store_id}", json={"quantity": 2}, headers=h)
    assert r.status_code == 409 and r.json()["detail"] == "below_reserved"
    assert _level(pid) == (5, 3)
    r = client.put(f"{B}/products/{pid}/stock?store_id={store_id}", json={"quantity": None}, headers=h)
    assert r.status_code == 409 and r.json()["detail"] == "stock_reserved"
    with SessionLocal() as db:
        db.query(StockLevel).filter_by(product_id=pid).one().reserved = 0
        db.commit()
    r = client.put(f"{B}/products/{pid}/stock?store_id={store_id}", json={"quantity": None}, headers=h)
    assert r.status_code == 200
    assert r.json() == {"product_id": str(pid), "tracked": False, "on_hand": 0, "reserved": 0}
    assert _level(pid) is None and _moves(pid) == [(-5, "adjustment")]


def test_bulk_create_skips_and_links():
    merchant_id, store_id, h = _setup()
    with SessionLocal() as db:
        _product(db, merchant_id, store_id, "EXIST")
        acc = _account(db, merchant_id, store_id)
        db.add(ProductCarrierLink(product_id=_product(db, merchant_id, store_id, "OLD").id,
                                  carrier_account_id=acc.id, external_product_id="PRELINKED"))
        acc_id = str(acc.id)
        db.commit()
    items = [{"sku": " A-1 ", "name": "A", "fulfillment": "carrier"}, {"sku": "a-1", "name": "dup"},
             {"sku": " exist", "name": "x"}, {"sku": "  ", "name": "blank"},
             {"sku": "PRELINKED", "name": "P", "fulfillment": "carrier"},
             {"sku": "M-1", "name": "M", "weight_grams": 50}]
    r = client.post(f"{B}/products/bulk?store_id={store_id}", json={"items": items, "carrier_account_id": acc_id}, headers=h)
    assert r.status_code == 201, r.text
    body = r.json()
    assert [p["sku"] for p in body["created"]] == ["A-1", "PRELINKED", "M-1"]
    assert body["skipped"] == ["a-1", "exist", ""]
    with SessionLocal() as db:
        ids = {p.sku: p.id for p in db.query(Product).filter_by(store_id=store_id)}
        ext = {l.external_product_id for l in db.query(ProductCarrierLink).filter_by(carrier_account_id=UUID(acc_id))}
    assert ext == {"A-1", "PRELINKED"}  # M-1 is merchant-fulfilled; PRELINKED not duplicated
    assert "A-1" in ids
    assert client.post(f"{B}/products/bulk?store_id={store_id}", json={"items": []}, headers=h).status_code == 422
    bad = client.post(f"{B}/products/bulk?store_id={store_id}", headers=h, json={
        "items": [{"sku": "Z", "name": "z"}], "carrier_account_id": "00000000-0000-0000-0000-000000000000"})
    assert bad.status_code == 404


def test_bulk_create_releases_unmapped_hold():
    merchant_id, store_id, h = _setup()
    with SessionLocal() as db:
        s, order = _shipment(db, merchant_id, store_id)
        s.hold_reason = "unmapped_product"
        order.items.append(OrderItem(sku="Zed-1", product_name="Zed", quantity=1, unit_price=Decimal("1")))
        sid = s.id
        db.commit()
    r = client.post(f"{B}/products/bulk?store_id={store_id}", json={"items": [{"sku": "zed-1", "name": "Zed"}]}, headers=h)
    assert r.status_code == 201, r.text
    from app.models.shipment import Shipment
    with SessionLocal() as db:
        assert db.get(Shipment, sid).hold_reason != "unmapped_product"


def test_update_sku():
    merchant_id, store_id, h = _setup()
    with SessionLocal() as db:
        a = _product(db, merchant_id, store_id, "AAA")
        _product(db, merchant_id, store_id, "BBB")
        aid = a.id
        db.commit()
    url = f"{B}/products/{aid}?store_id={store_id}"
    assert client.put(url, json={"sku": " aaa "}, headers=h).json()["sku"] == "aaa"
    r = client.put(url, json={"sku": "bbb"}, headers=h)
    assert r.status_code == 409 and r.json()["detail"] == "sku_already_exists"
    r = client.put(url, json={"sku": "CCC"}, headers=h)
    assert r.status_code == 200 and r.json()["sku"] == "CCC"
    assert client.put(url, json={"sku": ""}, headers=h).status_code == 422


def test_delete_product():
    merchant_id, store_id, h = _setup()
    with SessionLocal() as db:
        acc = _account(db, merchant_id, store_id)
        p = _product(db, merchant_id, store_id, "DEL", on_hand=0)
        db.add(ProductCarrierLink(product_id=p.id, carrier_account_id=acc.id, external_product_id="X"))
        db.add(StockMovement(product_id=p.id, warehouse_id=None, delta=0, reason="adjustment"))
        full = _product(db, merchant_id, store_id, "FULL", on_hand=3)
        pid, fid = p.id, full.id
        db.commit()
    r = client.delete(f"{B}/products/{pid}?store_id={store_id}", headers=h)
    assert r.status_code == 204 and r.content == b""
    with SessionLocal() as db:
        assert db.get(Product, pid) is None
        assert db.query(StockLevel).filter_by(product_id=pid).count() == 0
        assert db.query(ProductCarrierLink).filter_by(product_id=pid).count() == 0
        assert db.query(StockMovement).filter_by(product_id=pid).count() == 0
    r = client.delete(f"{B}/products/{fid}?store_id={store_id}", headers=h)
    assert r.status_code == 409 and r.json()["detail"] == "product_has_stock"
    assert client.delete(f"{B}/products/{pid}?store_id={store_id}", headers=h).status_code == 404


def test_restock_skips_deleted_product(ctx):
    from app.models.product import StockLevel
    from app.services.inventory_service import InventoryService
    db, merchant_id, store_id = ctx[0], ctx[1], ctx[2]
    product = _product(db, merchant_id, store_id, sku="GONE-1", on_hand=1)
    shipment, _order = _shipment(db, merchant_id, store_id, environment="live")
    service = InventoryService(db)
    service.reserve(shipment, [(product, None, 1)])
    service.consume(shipment)
    pid = product.id
    db.query(StockLevel).filter(StockLevel.product_id == pid).delete()
    db.delete(product)
    db.flush()
    service.restock(shipment)
    assert db.query(StockLevel).filter(StockLevel.product_id == pid).count() == 0
    assert (shipment.meta or {}).get("stock") == "restocked"
