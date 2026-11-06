"""TEST/LIVE config isolation, risk-profile audit, inventory env scoping, carrier link uniqueness."""
from datetime import datetime, timezone
from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.db.database import SessionLocal
from app.main import app
from app.models.audit_log import AuditLog
from app.models.carrier_account import CarrierAccount
from app.models.carrier_warehouse import CarrierWarehouse
from app.models.enums import MerchantStatus, OrderStatus
from app.models.merchant import Merchant
from app.models.order import Order
from app.models.order_item import OrderItem
from app.models.product import Product, StockLevel
from app.models.store import Store
from app.services.api_key_service import ApiKeyService
from app.services.inventory_service import InventoryService

client = TestClient(app)
DASHBOARD_SCOPES = [
    "orders:read", "orders:write", "risk_profile:read", "risk_profile:write",
    "shipping:read", "shipping:write", "inventory:read", "inventory:write",
]


def _merchant_with_keys():
    with SessionLocal() as db:
        merchant = Merchant(name="Iso", email=f"iso-{uuid4()}@ordium.local", status=MerchantStatus.ACTIVE,
                            is_shadow_mode_enabled=False)
        db.add(merchant)
        db.flush()
        store = Store(merchant_id=merchant.id, name="S", slug=f"iso-{uuid4().hex[:10]}", is_active=True)
        db.add(store)
        db.flush()
        _, live = ApiKeyService(db).create_key(merchant, "live", "live", DASHBOARD_SCOPES, key_kind="system")
        _, test = ApiKeyService(db).create_key(merchant, "test", "test", DASHBOARD_SCOPES, key_kind="system")
        db.commit()
        return merchant.id, store.id, {"Authorization": f"Bearer {live}"}, {"Authorization": f"Bearer {test}"}


# ------------------------------------------------------------ shared settings

def test_test_key_cannot_change_shared_risk_profile():
    _, _, live, test = _merchant_with_keys()
    before = client.get("/api/v1/risk-profile", headers=live).json()
    denied = client.patch("/api/v1/risk-profile", json={"review_threshold": 10}, headers=test)
    assert denied.status_code == 403
    assert denied.json()["detail"] == "shared_setting_requires_live_key"
    after = client.get("/api/v1/risk-profile", headers=live)
    assert after.json()["review_threshold"] == before["review_threshold"]
    assert after.headers["X-Ordium-Config-Scope"] == "merchant"
    # Reading is still allowed with a TEST key.
    assert client.get("/api/v1/risk-profile", headers=test).status_code == 200


def test_test_key_cannot_change_shared_shipping_or_confirmation_settings():
    _, store_id, live, test = _merchant_with_keys()
    denied = client.put(f"/api/v1/shipping/settings?store_id={store_id}", json={"low_stock_days": 3}, headers=test)
    assert denied.status_code == 403
    ok = client.put(f"/api/v1/shipping/settings?store_id={store_id}", json={"low_stock_days": 3}, headers=live)
    assert ok.status_code == 200, ok.text
    assert ok.headers["X-Ordium-Config-Scope"] == "store"

    body = {"whatsapp_enabled": True, "decisions": ["review"], "auto_update_status": False}
    assert client.put("/api/v1/confirmation-settings", json=body, headers=test).status_code == 403
    live_put = client.put("/api/v1/confirmation-settings", json=body, headers=live)
    assert live_put.status_code == 200, live_put.text
    assert live_put.json()["scope"] == "merchant"


# --------------------------------------------------------- risk profile audit

def test_risk_profile_update_is_audited_with_before_after_and_versions():
    merchant_id, _, live, _ = _merchant_with_keys()
    before = client.get("/api/v1/risk-profile", headers=live).json()
    new_review = before["review_threshold"] - 1
    response = client.patch("/api/v1/risk-profile", json={"review_threshold": new_review}, headers=live)
    assert response.status_code == 200, response.text
    with SessionLocal() as db:
        entry = db.scalar(select(AuditLog).where(
            AuditLog.merchant_id == merchant_id, AuditLog.action == "risk_profile.updated"))
        assert entry is not None
        meta = entry.metadata_json if hasattr(entry, "metadata_json") else entry.meta
        assert meta["fields"] == ["review_threshold"]
        assert meta["before"] == {"review_threshold": before["review_threshold"]}
        assert meta["after"] == {"review_threshold": new_review}
        assert meta["version"] == meta["previous_version"] + 1
        assert entry.api_key_id is not None


def test_rejected_risk_profile_update_is_not_persisted_or_audited():
    merchant_id, _, live, _ = _merchant_with_keys()
    before = client.get("/api/v1/risk-profile", headers=live).json()
    bad = client.patch("/api/v1/risk-profile", json={"review_threshold": before["reject_threshold"]}, headers=live)
    assert bad.status_code == 422
    assert client.get("/api/v1/risk-profile", headers=live).json() == before
    with SessionLocal() as db:
        assert db.scalar(select(AuditLog).where(
            AuditLog.merchant_id == merchant_id, AuditLog.action == "risk_profile.updated")) is None


# ------------------------------------------------------- inventory env scoping

def _account(db, merchant_id, store_id, environment):
    acc = CarrierAccount(merchant_id=merchant_id, store_id=store_id, environment=environment, carrier_code="sandbox",
                         display_name=environment, status="active")
    db.add(acc)
    db.flush()
    wh = CarrierWarehouse(carrier_account_id=acc.id, external_id=f"W-{environment}", name=environment)
    db.add(wh)
    db.flush()
    return acc, wh


def _shipped_order(db, merchant_id, store_id, environment, sku, qty):
    order = Order(merchant_id=merchant_id, store_id=store_id, external_order_id=f"o-{uuid4()}",
                  status=OrderStatus.SHIPPED, total_amount=100, currency="DZD", first_name="A", last_name="B",
                  environment=environment, data_origin="real", created_at=datetime.now(timezone.utc))
    db.add(order)
    db.flush()
    db.add(OrderItem(order_id=order.id, sku=sku, product_name=sku, quantity=qty, unit_price=100))
    db.flush()


def test_test_stock_and_sales_do_not_distort_live_inventory():
    merchant_id, store_id, _, _ = _merchant_with_keys()
    with SessionLocal() as db:
        _, live_wh = _account(db, merchant_id, store_id, "live")
        _, test_wh = _account(db, merchant_id, store_id, "test")
        product = Product(merchant_id=merchant_id, store_id=store_id, sku="ISO-1", name="ISO-1", fulfillment="carrier")
        db.add(product)
        db.flush()
        db.add_all([
            StockLevel(product_id=product.id, warehouse_id=live_wh.id, on_hand=10, reserved=0, inbound=0),
            StockLevel(product_id=product.id, warehouse_id=test_wh.id, on_hand=1000, reserved=0, inbound=0),
            StockLevel(product_id=product.id, warehouse_id=None, on_hand=5, reserved=0, inbound=0),
        ])
        db.flush()
        _shipped_order(db, merchant_id, store_id, "test", "ISO-1", 3000)
        service = InventoryService(db)
        # Merchant-location stock is shared; carrier stock follows its account's env.
        assert service.total_available(product.id, "live") == 15
        assert service.total_available(product.id, "test") == 1005
        assert service.daily_averages(store_id, "live") == {}
        assert service.daily_averages(store_id, "test")
        assert service.is_low(product, environment="live") is False
        _shipped_order(db, merchant_id, store_id, "live", "ISO-1", 300)
        assert service.is_low(product, environment="live") is True
        db.rollback()


# ---------------------------------------------------- carrier link uniqueness

def test_duplicate_external_product_id_is_rejected_with_conflict():
    merchant_id, store_id, live, _ = _merchant_with_keys()
    with SessionLocal() as db:
        acc, _ = _account(db, merchant_id, store_id, "live")
        p1 = Product(merchant_id=merchant_id, store_id=store_id, sku="A-1", name="A", fulfillment="carrier")
        p2 = Product(merchant_id=merchant_id, store_id=store_id, sku="B-1", name="B", fulfillment="carrier")
        db.add_all([p1, p2])
        db.commit()
        acc_id, p1_id, p2_id = acc.id, p1.id, p2.id
    body = {"carrier_account_id": str(acc_id), "external_product_id": "EXT-1"}
    first = client.post(f"/api/v1/inventory/products/{p1_id}/links?store_id={store_id}", json=body, headers=live)
    assert first.status_code == 201, first.text
    # Re-linking the same product to the same external id stays idempotent.
    again = client.post(f"/api/v1/inventory/products/{p1_id}/links?store_id={store_id}", json=body, headers=live)
    assert again.status_code == 201, again.text
    clash = client.post(f"/api/v1/inventory/products/{p2_id}/links?store_id={store_id}", json=body, headers=live)
    assert clash.status_code == 409


# ------------------------------------------------- business category sync (API side)

def test_internal_business_category_update_is_idempotent_and_authenticated():
    internal = {"X-ORDIUM-Internal-Key": "pytest-internal-shared-secret-that-is-long-enough-123"}
    merchant_id, _, _, _ = _merchant_with_keys()
    url = f"/internal/v1/merchants/{merchant_id}/business-category"
    assert client.put(url, json={"business_type": "Électroménager"}).status_code == 401
    for _ in range(2):
        response = client.put(url, json={"business_type": "Électroménager"}, headers=internal)
        assert response.status_code == 200, response.text
        assert response.json()["primary_business_category"] == "home_appliances"
    with SessionLocal() as db:
        assert db.get(Merchant, merchant_id).primary_business_category == "home_appliances"
        audits = db.scalars(select(AuditLog).where(
            AuditLog.merchant_id == merchant_id, AuditLog.action == "merchant.business_category.updated")).all()
        assert len(audits) == 1
    assert client.put(f"/internal/v1/merchants/{uuid4()}/business-category", json={"business_type": "x"},
                      headers=internal).status_code == 404


# ------------------------------------------------ newly exposed signal weights

def test_hidden_signal_weights_are_readable_writable_and_validated():
    from app.api.v1.risk_profile import EXPOSED_SIGNAL_WEIGHTS

    _, _, live, test = _merchant_with_keys()
    current = client.get("/api/v1/risk-profile", headers=live).json()
    for field in EXPOSED_SIGNAL_WEIGHTS:
        assert isinstance(current[field], int), field
    assert isinstance(current["version"], int)
    updated = client.patch("/api/v1/risk-profile", json={"tor_score": 33, "unusual_value_score": 0}, headers=live)
    assert updated.status_code == 200, updated.text
    assert updated.json()["tor_score"] == 33 and updated.json()["unusual_value_score"] == 0
    assert updated.json()["version"] == current["version"] + 1
    assert client.patch("/api/v1/risk-profile", json={"tor_score": 101}, headers=live).status_code == 422
    assert client.patch("/api/v1/risk-profile", json={"bot_activity_score": -1}, headers=live).status_code == 422
    assert client.patch("/api/v1/risk-profile", json={"tor_score": 5}, headers=test).status_code == 403
