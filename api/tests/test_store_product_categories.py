"""Store product types and product categories."""
from uuid import UUID, uuid4

from fastapi.testclient import TestClient

from app.db.database import SessionLocal
from app.main import app
from app.models.enums import MerchantStatus
from app.models.merchant import Merchant
from app.models.order_item import OrderItem
from app.models.store import Store
from app.services.api_key_service import ApiKeyService

client = TestClient(app)
SCOPES = ["keys:manage", "inventory:read", "inventory:write", "orders:write", "orders:read"]


def _key(db):
    merchant = Merchant(name="Cat", email=f"cat-{uuid4()}@ordium.local", status=MerchantStatus.ACTIVE)
    db.add(merchant)
    db.flush()
    key, raw = ApiKeyService(db).create_key(merchant=merchant, name="cat", environment="live", scopes=SCOPES)
    db.commit()
    return merchant, key, {"Authorization": f"Bearer {raw}"}


def test_store_is_created_with_its_product_types():
    db = SessionLocal()
    try:
        _, _, headers = _key(db)
        created = client.post("/api/v1/stores", headers=headers,
                              json={"name": "Boutique Lina", "product_categories": ["ملابس", "beauty", "fashion"]})
        assert created.status_code == 201, created.text
        assert created.json()["product_categories"] == ["fashion", "beauty_cosmetics"]  # aliases, no duplicates
        listed = client.get("/api/v1/stores", headers=headers).json()
        assert any(s["product_categories"] == ["fashion", "beauty_cosmetics"] for s in listed)
        assert client.post("/api/v1/stores", headers=headers,
                           json={"name": "X store", "product_categories": ["spaceships"]}).status_code == 422
        # Older clients that send no types still work.
        assert client.post("/api/v1/stores", headers=headers, json={"name": "Plain"}).json()["product_categories"] == []
        categories = client.get("/api/v1/stores/categories", headers=headers).json()["data"]
        assert "fashion" in categories and categories[-1] == "other"
    finally:
        db.close()


def test_store_types_can_be_changed_and_are_kept_when_omitted():
    db = SessionLocal()
    try:
        _, _, headers = _key(db)
        store = client.post("/api/v1/stores", headers=headers, json={"name": "Tech DZ", "product_categories": ["electronics"]}).json()
        same = client.patch(f"/api/v1/stores/{store['id']}", headers=headers, json={"name": "Tech DZ 2", "is_active": True}).json()
        assert same["product_categories"] == ["electronics"]
        changed = client.patch(f"/api/v1/stores/{store['id']}", headers=headers,
                               json={"name": "Tech DZ 2", "is_active": True, "product_categories": ["home_appliances", "electronics"]}).json()
        assert changed["product_categories"] == ["home_appliances", "electronics"]
    finally:
        db.close()


def test_product_category_defaults_to_store_type_and_is_editable():
    db = SessionLocal()
    try:
        _, key, headers = _key(db)
        store = db.get(Store, key.store_id)
        store.product_categories = ["fashion", "jewelry"]
        db.commit()
        default = client.post("/api/v1/inventory/products", headers=headers, json={"sku": "ROBE-1", "name": "Robe"}).json()
        assert default["category"] == "fashion"
        chosen = client.post("/api/v1/inventory/products", headers=headers,
                             json={"sku": "BAGUE-1", "name": "Bague", "category": "bijoux"}).json()
        assert chosen["category"] == "jewelry"
        assert client.post("/api/v1/inventory/products", headers=headers,
                           json={"sku": "Z-1", "name": "Z", "category": "rockets"}).status_code == 422
        edited = client.put(f"/api/v1/inventory/products/{default['id']}", headers=headers, json={"category": "beauty"}).json()
        assert edited["category"] == "beauty_cosmetics"
        bulk = client.post("/api/v1/inventory/products/bulk", headers=headers,
                           json={"items": [{"sku": "B-1", "name": "B"}, {"sku": "B-2", "name": "C", "category": "sports"}]}).json()
        assert [p["category"] for p in bulk["created"]] == ["fashion", "sports"]
    finally:
        db.close()


def test_order_items_without_category_take_the_catalogue_category():
    db = SessionLocal()
    try:
        _, key, headers = _key(db)
        client.post("/api/v1/inventory/products", headers=headers, json={"sku": "PH-9", "name": "Phone", "category": "electronics"})
        order = client.post("/api/v1/orders", headers=headers, json={
            "external_order_id": f"cat-{uuid4()}", "first_name": "Sami", "last_name": "Kaci",
            "phone": f"0667{uuid4().int % 10**6:06d}", "wilaya": "Alger", "commune": "Bab Ezzouar",
            "address": "5 Rue Hassiba", "total_amount": "30000.00",
            "items": [
                {"product_name": "Phone", "sku": " ph-9 ", "quantity": 1, "unit_price": "29000.00"},
                {"product_name": "Case", "sku": "CASE-1", "quantity": 1, "unit_price": "1000.00"},
                {"product_name": "Scarf", "sku": "PH-9", "product_category": "fashion", "quantity": 1, "unit_price": "1000.00"},
            ],
        })
        assert order.status_code == 201, order.text
        items = {i.product_name: i.product_category_normalized for i in
                 db.query(OrderItem).filter(OrderItem.order_id == UUID(order.json()["order_id"]))}
        assert items == {"Phone": "electronics", "Case": None, "Scarf": "fashion"}  # sent category wins
    finally:
        db.close()
