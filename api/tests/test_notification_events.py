"""Notification centre: shared notify() rules, the list/summary API and event coverage."""
from datetime import timedelta
from types import SimpleNamespace
from urllib.parse import quote
from uuid import uuid4

from fastapi.testclient import TestClient

from app.db.database import SessionLocal
from app.main import app
from app.models.enums import MerchantStatus
from app.models.merchant import Merchant
from app.models.notification import Notification
from app.models.product import Product, StockLevel
from app.models.store import Store
from app.services.api_key_service import ApiKeyService
from app.services.inventory_service import InventoryService
from app.services.notification_service import category_for, notify
from app.services.usage_service import enforce_live_quota

client = TestClient(app)


def _setup(environment="test", scopes=("orders:read",)):
    with SessionLocal() as db:
        merchant = Merchant(name="N", email=f"n-{uuid4()}@ordium.local", status=MerchantStatus.ACTIVE)
        db.add(merchant)
        db.flush()
        store = Store(merchant_id=merchant.id, name="S", slug=f"n-{uuid4().hex[:8]}", is_active=True)
        db.add(store)
        db.flush()
        _, raw = ApiKeyService(db).create_key(merchant, "dash", environment, list(scopes), store_id=store.id)
        db.commit()
        return merchant.id, store.id, {"Authorization": f"Bearer {raw}"}


def _kinds(db, merchant_id):
    return [n.notification_type for n in db.query(Notification).filter(Notification.merchant_id == merchant_id)]


def test_category_for_maps_prefixes():
    assert category_for("order.risk.reject") == "orders"
    assert category_for("shipment.held") == "shipping"
    assert category_for("inventory.low_stock") == "inventory"
    assert category_for("webhook.delivery_failed") == "integrations"
    assert category_for("security.api_key_created") == "account"
    assert category_for("something.else") == "system"


def test_notify_dedupes_by_resource_and_window():
    merchant_id, store_id, _ = _setup()
    with SessionLocal() as db:
        args = dict(merchant_id=merchant_id, environment="test", store_id=store_id, kind="inventory.low_stock",
                    title="t", message="m", resource_id="p1")
        assert notify(db, **args, dedupe=True) is not None
        assert notify(db, **args, dedupe=True) is None
        assert notify(db, **{**args, "resource_id": "p2"}, dedupe=True) is not None
        assert notify(db, **args, dedupe=timedelta(hours=1)) is None
        # An unknown severity never reaches the dashboard as-is.
        item = notify(db, **{**args, "resource_id": "p3"}, severity="loud")
        assert item.severity == "info"
        db.commit()
        assert _kinds(db, merchant_id).count("inventory.low_stock") == 3


def test_list_filters_pagination_and_account_wide_alerts():
    merchant_id, store_id, headers = _setup()
    with SessionLocal() as db:
        other = Store(merchant_id=merchant_id, name="Other", slug=f"o-{uuid4().hex[:8]}", is_active=True)
        db.add(other)
        db.flush()
        for i in range(5):
            notify(db, merchant_id=merchant_id, environment="test", store_id=store_id, kind="shipment.held",
                   severity="warning", title=f"h{i}", message="m")
        notify(db, merchant_id=merchant_id, environment="test", store_id=store_id, kind="order.confirmation.confirmed",
               title="c", message="m")
        notify(db, merchant_id=merchant_id, environment="test", kind="usage.quota_warning", severity="warning",
               title="account-wide", message="m")
        notify(db, merchant_id=merchant_id, environment="test", store_id=other.id, kind="shipment.held",
               title="other store", message="m")
        db.commit()

    body = client.get(f"/api/v1/notifications?store_id={store_id}", headers=headers).json()
    titles = {item["title"] for item in body["data"]}
    assert "account-wide" in titles and "other store" not in titles
    assert body["unread_count"] == 7

    shipping = client.get(f"/api/v1/notifications?store_id={store_id}&category=shipping", headers=headers).json()
    assert {item["category"] for item in shipping["data"]} == {"shipping"}
    assert shipping["pagination"]["total"] == 5

    actionable = client.get(f"/api/v1/notifications?store_id={store_id}&severity=actionable", headers=headers).json()
    assert all(item["severity"] in {"warning", "error", "critical"} for item in actionable["data"])
    assert len(actionable["data"]) == 6

    seen, cursor = [], None
    while True:
        url = f"/api/v1/notifications?store_id={store_id}&limit=2" + (f"&cursor={quote(cursor)}" if cursor else "")
        page = client.get(url, headers=headers).json()
        seen += [item["id"] for item in page["data"]]
        cursor = page["pagination"]["next_cursor"]
        if not page["pagination"]["has_more"]:
            break
    assert len(seen) == len(set(seen)) == 7

    assert client.get(f"/api/v1/notifications?store_id={store_id}&category=nope", headers=headers).status_code == 422
    assert client.get(f"/api/v1/notifications?store_id={store_id}&cursor=bad", headers=headers).status_code == 422


def test_summary_and_read_all_by_category():
    merchant_id, store_id, headers = _setup()
    with SessionLocal() as db:
        notify(db, merchant_id=merchant_id, environment="test", store_id=store_id, kind="order.risk.reject",
               severity="critical", title="r", message="m")
        notify(db, merchant_id=merchant_id, environment="test", store_id=store_id, kind="security.api_key_created",
               title="k", message="m")
        db.commit()

    summary = client.get(f"/api/v1/notifications/summary?store_id={store_id}", headers=headers).json()
    assert summary["unread_count"] == 2
    assert summary["actionable_unread"] == 1
    assert summary["by_category"] == {"orders": 1, "account": 1}
    assert summary["latest"]["notification_type"] in {"order.risk.reject", "security.api_key_created"}

    marked = client.post(f"/api/v1/notifications/read-all?store_id={store_id}&category=orders", headers=headers)
    assert marked.json() == {"updated": 1}
    summary = client.get(f"/api/v1/notifications/summary?store_id={store_id}", headers=headers).json()
    assert summary["by_category"] == {"account": 1}


def test_api_key_lifecycle_notifies():
    merchant_id, store_id, headers = _setup("live", scopes=("keys:manage", "orders:read"))
    created = client.post("/api/v1/api-keys", headers=headers,
                          json={"name": "shop", "environment": "live", "scopes": ["orders:read"], "store_id": str(store_id)})
    assert created.status_code == 201
    revoked = client.post(f"/api/v1/api-keys/{created.json()['id']}/revoke?store_id={store_id}", headers=headers)
    assert revoked.status_code == 200
    with SessionLocal() as db:
        kinds = _kinds(db, merchant_id)
    assert "security.api_key_created" in kinds and "security.api_key_revoked" in kinds


def test_quota_alerts_once_per_period(monkeypatch):
    import app.services.usage_service as usage_service

    merchant_id, _, _ = _setup("live")
    real = usage_service.get_live_usage
    state = SimpleNamespace(used=0)
    monkeypatch.setattr(usage_service, "get_live_usage",
                        lambda db_, merchant: {**real(db_, merchant), "evaluations_used": state.used})
    with SessionLocal() as db:
        db.get(Merchant, merchant_id).monthly_order_limit = 5
        db.commit()
        # Orders 3, 4, 4 (retry) and 5 of 5: 80% alerts once, the last allowed order alerts "reached".
        for used in (2, 3, 3, 4):
            state.used = used
            enforce_live_quota(db, merchant_id)
        db.commit()
        kinds = _kinds(db, merchant_id)
    assert kinds.count("usage.quota_warning") == 1
    assert kinds.count("usage.quota_reached") == 1


def test_out_of_stock_alert_respects_setting_and_window():
    merchant_id, store_id, _ = _setup()
    with SessionLocal() as db:
        product = Product(merchant_id=merchant_id, store_id=store_id, sku="SKU-1", name="Shoe", fulfillment="carrier")
        db.add(product)
        db.flush()
        db.add(StockLevel(product_id=product.id, warehouse_id=None, on_hand=0, reserved=0, inbound=0))
        db.flush()
        service = InventoryService(db)
        service.check_stock_alerts({product.id})
        service.check_stock_alerts({product.id})
        db.commit()
        alerts = db.query(Notification).filter(Notification.merchant_id == merchant_id).all()
    assert [a.notification_type for a in alerts] == ["inventory.out_of_stock"]
    assert alerts[0].environment == "live" and alerts[0].metadata_json["sku"] == "SKU-1"


def test_failed_webhook_alerts_once_per_window():
    from scripts.dispatch_webhooks import _notify_failed

    merchant_id, store_id, _ = _setup()
    endpoint = SimpleNamespace(id=uuid4(), merchant_id=merchant_id, environment="test", store_id=store_id,
                               url="https://example.com/hook")
    delivery = SimpleNamespace(endpoint=endpoint, event_type="order.risk_assessed", attempts=8)
    with SessionLocal() as db:
        _notify_failed(db, delivery, "HTTP 500")
        _notify_failed(db, delivery, "HTTP 500")
        db.commit()
        assert _kinds(db, merchant_id) == ["webhook.delivery_failed"]
