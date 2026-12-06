"""Editing an order during confirmation: PATCH /api/v1/orders/{id} (D14–D17)."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from urllib.parse import quote
from uuid import UUID, uuid4

from fastapi.testclient import TestClient

from app.core.config import settings
from app.db.database import SessionLocal
from app.main import app
from app.models.address_identifier import AddressIdentifier
from app.models.audit_log import AuditLog
from app.models.carrier_account import CarrierAccount
from app.models.carrier_warehouse import CarrierWarehouse
from app.models.enums import MerchantStatus, OrderStatus
from app.models.merchant import Merchant
from app.models.order import Order
from app.models.order_confirmation_attempt import OrderConfirmationAttempt
from app.models.phone_identifier import PhoneIdentifier
from app.models.phone_list_entry import PhoneListEntry
from app.models.product import Product, StockLevel
from app.models.risk_assessment import RiskAssessment
from app.models.shipment import Shipment
from app.models.store import Store
from app.models.webhook_delivery import WebhookDelivery
from app.models.webhook_endpoint import WebhookEndpoint
from app.services.api_key_service import ApiKeyService
from app.services.webhook_service import WebhookService

client = TestClient(app)


def _member(actor_id, name="Sara", workspace=True):
    headers = {
        "X-ORDIUM-Internal-Key": settings.ordium_internal_shared_secret,
        "X-Ordium-Actor-Id": actor_id,
        "X-Ordium-Actor-Name-Encoded": quote(name, safe=""),
    }
    if workspace:
        headers["X-Ordium-Workspace"] = "queue"
    return headers


class World:
    def __init__(self, db, carrier=False, stock=5):
        self.merchant = Merchant(name="Edit", email=f"edit-{uuid4()}@ordium.local", status=MerchantStatus.ACTIVE,
                                 is_shadow_mode_enabled=False)
        db.add(self.merchant)
        db.flush()
        _key, raw = ApiKeyService(db).create_key(self.merchant, "edit", "test", ["orders:read", "orders:write"])
        self.headers = {"Authorization": f"Bearer {raw}"}
        self.store = db.query(Store).filter(Store.merchant_id == self.merchant.id).one()
        self.warehouse = None
        self.product = None
        if carrier:
            account = CarrierAccount(merchant_id=self.merchant.id, store_id=self.store.id, environment="test",
                                     carrier_code="sandbox", display_name=f"sb-{uuid4().hex[:4]}", status="active",
                                     created_at=datetime.now(timezone.utc) - timedelta(hours=1))
            db.add(account)
            db.flush()
            self.warehouse = CarrierWarehouse(carrier_account_id=account.id, external_id="ALG", name="ALG")
            db.add(self.warehouse)
            db.flush()
            self.product = self.add_product(db, "CAR", stock)
        db.commit()

    def add_product(self, db, sku, stock):
        product = Product(merchant_id=self.merchant.id, store_id=self.store.id, sku=sku, name=f"Produit {sku}",
                          fulfillment="carrier")
        db.add(product)
        db.flush()
        db.add(StockLevel(product_id=product.id, warehouse_id=self.warehouse.id, on_hand=stock, reserved=0, inbound=0))
        db.flush()
        return product

    def order(self, *, phone="0555123456", address="12 rue Didouche", commune="Sidi M'Hamed", wilaya="Alger",
              items=(("CAR", 2, "1000"),), total="2400"):
        body = {
            "external_order_id": f"E-{uuid4().hex[:10]}", "first_name": "Amina", "last_name": "Benali",
            "phone": phone, "wilaya": wilaya, "commune": commune, "address": address, "total_amount": total,
            "items": [{"product_name": f"Produit {sku}", "sku": sku, "quantity": qty, "unit_price": price}
                      for sku, qty, price in items],
        }
        response = client.post("/api/v1/orders", json=body, headers=self.headers)
        assert response.status_code == 201, response.text
        return UUID(response.json()["order_id"])

    def patch(self, order_id, body, headers=None):
        return client.patch(f"/api/v1/orders/{order_id}", json=body, headers={**self.headers, **(headers or {})})


def _reserved(db, product_id, warehouse_id):
    db.expire_all()
    return db.query(StockLevel).filter_by(product_id=product_id, warehouse_id=warehouse_id).one().reserved


def test_edit_address_links_new_identifier_without_touching_shared_row():
    with SessionLocal() as db:
        world = World(db)
        first, second = world.order(), world.order()
        shared_id = db.get(Order, first).address_identifier_id
        assert db.get(Order, second).address_identifier_id == shared_id
        shared_before = db.get(AddressIdentifier, shared_id).normalized_address

        response = world.patch(first, {"wilaya": "Oran", "commune": "Bir El Djir", "address": "5 cité 200 logements"})
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["wilaya"] == "Oran" and body["commune"] == "Bir El Djir"
        assert body["edited_after_scoring"] is True and body["flags"] == []

        db.expire_all()
        edited = db.get(Order, first)
        assert edited.address_identifier_id != shared_id and edited.edited_after_scoring is True
        shared = db.get(AddressIdentifier, shared_id)
        assert shared.normalized_address == shared_before and shared.wilaya == "Alger"
        assert db.get(Order, second).address_identifier_id == shared_id
        # Risk is not re-scored (D15).
        assert db.query(RiskAssessment).filter(RiskAssessment.order_id == first).count() == 1

        # Editing back to the shared address reuses the existing row (get-or-create).
        back = world.patch(first, {"wilaya": "Alger", "commune": "Sidi M'Hamed", "address": "12 rue Didouche"})
        assert back.status_code == 200, back.text
        db.expire_all()
        assert db.get(Order, first).address_identifier_id == shared_id

        # Only the commune: the street line is kept.
        only_commune = world.patch(first, {"commune": "Bab El Oued"})
        assert only_commune.status_code == 200, only_commune.text
        db.expire_all()
        moved = db.get(Order, first).address_identifier
        assert moved.commune == "Bab El Oued" and moved.normalized_address.startswith("12 rue didouche")

        # Commune of another wilaya / unknown wilaya are refused.
        assert world.patch(first, {"wilaya": "Oran", "commune": "Bab El Oued"}).status_code == 422
        assert world.patch(first, {"wilaya": "Atlantis", "commune": "Nowhere"}).status_code == 422


def test_edit_rejected_once_shipment_sent():
    with SessionLocal() as db:
        world = World(db, carrier=True)
        order_id = world.order()
        shipment = db.query(Shipment).filter(Shipment.order_id == order_id).one()
        assert shipment.status == "pending_dispatch"

        # An unsent shipment does not block the edit.
        assert world.patch(order_id, {"first_name": "Nadia"}).status_code == 200

        shipment.status, shipment.tracking_number = "accepted", "TRK-1"
        db.commit()
        response = world.patch(order_id, {"first_name": "Sara", "total_amount": "9000"},
                               headers={"X-Ordium-Workspace": "queue"})
        assert response.status_code == 409, response.text
        detail = response.json()["detail"]
        assert detail["code"] == "not_editable" and detail["reason"] == "shipment_sent"
        db.expire_all()
        order = db.get(Order, order_id)
        assert order.first_name == "Nadia" and order.total_amount == Decimal("2400.00")  # nothing partial

        # Without the workspace header the detail stays a plain message.
        plain = world.patch(order_id, {"first_name": "Sara"})
        assert plain.status_code == 409 and isinstance(plain.json()["detail"], str)

        # A cancelled order is past editing too.
        other = world.order()
        db.get(Order, other).status = OrderStatus.CANCELLED
        db.commit()
        cancelled = world.patch(other, {"first_name": "Sara"}, headers={"X-Ordium-Workspace": "queue"})
        assert cancelled.status_code == 409 and cancelled.json()["detail"]["reason"] == "status"


def test_edit_phone_invalid_rejected():
    with SessionLocal() as db:
        world = World(db)
        order_id = world.order()
        for bad in ("12345678901", "0055512345", "phone-number", "+33 6 12 34 56 78"):
            assert world.patch(order_id, {"phone": bad}).status_code == 422, bad
        db.expire_all()
        assert db.get(Order, order_id).phone_identifier.phone == "0555123456"

        old_identifier = db.get(Order, order_id).phone_identifier_id
        ok = world.patch(order_id, {"phone": "+213 661 22 33 44"})
        assert ok.status_code == 200, ok.text
        assert ok.json()["phone"] == "0661223344"
        db.expire_all()
        assert db.get(PhoneIdentifier, old_identifier).phone == "0555123456"  # shared row untouched
        assert db.get(Order, order_id).phone_identifier_id != old_identifier


def test_edit_phone_to_blocked_number_flags_review():
    with SessionLocal() as db:
        world = World(db, carrier=True)
        order_id = world.order()
        db.add(PhoneListEntry(merchant_id=world.merchant.id, phone="0770998877", list_type="block"))
        order = db.get(Order, order_id)
        order.queue_state = "scheduled"
        order.callback_at = datetime.now(timezone.utc) + timedelta(hours=2)
        db.commit()
        assessments = db.query(RiskAssessment).filter(RiskAssessment.order_id == order_id).count()

        response = world.patch(order_id, {"phone": "0770 99 88 77"})
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["flags"] == ["phone_blocked"] and body["phone"] == "0770998877"
        assert body["edited_after_scoring"] is True

        db.expire_all()
        order = db.get(Order, order_id)
        assert order.queue_state == "open" and order.callback_at is None and order.status == OrderStatus.PENDING
        assert db.query(OrderConfirmationAttempt).filter(OrderConfirmationAttempt.order_id == order_id).count() == 0
        assert db.query(RiskAssessment).filter(RiskAssessment.order_id == order_id).count() == assessments
        shipment = db.query(Shipment).filter(Shipment.order_id == order_id).one()
        assert shipment.hold_reason == "review" and shipment.next_attempt_at is None


def test_quantity_change_adjusts_reserved_stock():
    with SessionLocal() as db:
        world = World(db, carrier=True, stock=5)
        order_id = world.order(items=(("CAR", 2, "1000"),), total="2400")  # delivery fee 400
        product_id, warehouse_id = world.product.id, world.warehouse.id
        assert _reserved(db, product_id, warehouse_id) == 2
        line_id = db.get(Order, order_id).items[0].id

        response = world.patch(order_id, {"items": [{"id": str(line_id), "quantity": 3}]})
        assert response.status_code == 200, response.text
        body = response.json()
        assert Decimal(body["total_amount"]) == Decimal("3400")  # 3 x 1000 + the unchanged 400 fee
        assert body["items"][0]["quantity"] == 3
        assert _reserved(db, product_id, warehouse_id) == 3
        shipment = db.query(Shipment).filter(Shipment.order_id == order_id).one()
        assert shipment.cod_amount == Decimal("3400.00") and shipment.allocations[0]["quantity"] == 3

        # Add a catalogue product: its stock is reserved too.
        extra = world.add_product(db, "BAG", 4)
        db.commit()
        added = world.patch(order_id, {"items": [{"product_id": str(extra.id), "quantity": 2, "unit_price": "500"}]})
        assert added.status_code == 200, added.text
        assert Decimal(added.json()["total_amount"]) == Decimal("4400")
        assert _reserved(db, extra.id, warehouse_id) == 2 and _reserved(db, product_id, warehouse_id) == 3

        # Remove a line: its reservation goes away; the last line cannot be removed.
        bag_line = next(i for i in added.json()["items"] if i["sku"] == "BAG")
        removed = world.patch(order_id, {"items": [{"id": bag_line["id"], "remove": True}]})
        assert removed.status_code == 200, removed.text
        assert _reserved(db, extra.id, warehouse_id) == 0
        last = world.patch(order_id, {"items": [{"id": str(line_id), "remove": True}]})
        assert last.status_code == 422
        assert _reserved(db, product_id, warehouse_id) == 3

        # Adding needs a product of this store and a price.
        assert world.patch(order_id, {"items": [{"product_id": str(uuid4()), "unit_price": "1"}]}).status_code == 422
        assert world.patch(order_id, {"items": [{"product_id": str(extra.id)}]}).status_code == 422


def test_upsell_recorded_on_next_attempt_by_claimer():
    with SessionLocal() as db:
        world = World(db)
        order_id = world.order(total="2400")
        a, b = _member("member-a", "Sara"), _member("member-b", "Yacine")
        assert client.post(f"/api/v1/orders/{order_id}/claim", headers={**world.headers, **a}).status_code == 200

        # Another member cannot edit while the claim is valid.
        blocked = world.patch(order_id, {"first_name": "X"}, headers=b)
        assert blocked.status_code == 409 and blocked.json()["detail"]["code"] == "claimed_by_other"

        assert world.patch(order_id, {"total_amount": "2900"}, headers=a).status_code == 200
        db.expire_all()
        assert db.get(Order, order_id).pending_upsell == Decimal("500.00")

        attempt = client.post(f"/api/v1/orders/{order_id}/confirmation-attempts",
                              json={"channel": "manual_call", "outcome": "confirmed"},
                              headers={**world.headers, **a})
        assert attempt.status_code == 201, attempt.text
        db.expire_all()
        row = db.get(OrderConfirmationAttempt, UUID(attempt.json()["id"]))
        assert row.upsell_amount == Decimal("500.00") and row.actor_id == "member-a"
        assert db.get(Order, order_id).pending_upsell is None

        # A different actor's next attempt discards the upsell without attributing it.
        other = world.order(total="2400")
        assert client.post(f"/api/v1/orders/{other}/claim", headers={**world.headers, **a}).status_code == 200
        assert world.patch(other, {"total_amount": "3000"}, headers=a).status_code == 200
        assert client.delete(f"/api/v1/orders/{other}/claim", headers={**world.headers, **a}).status_code == 204
        assert client.post(f"/api/v1/orders/{other}/claim", headers={**world.headers, **b}).status_code == 200
        attempt_b = client.post(f"/api/v1/orders/{other}/confirmation-attempts",
                                json={"channel": "manual_call", "outcome": "confirmed"},
                                headers={**world.headers, **b})
        assert attempt_b.status_code == 201, attempt_b.text
        db.expire_all()
        assert db.get(OrderConfirmationAttempt, UUID(attempt_b.json()["id"])).upsell_amount is None
        assert db.get(Order, other).pending_upsell is None


def test_edit_writes_audit_diff_and_webhook():
    assert "order.updated" in WebhookService.ALLOWED_EVENTS
    with SessionLocal() as db:
        world = World(db)
        order_id = world.order(total="2400")
        db.add(WebhookEndpoint(merchant_id=world.merchant.id, store_id=world.store.id, environment="test",
                               url="https://example.invalid/h", signing_secret_encrypted=b"x", is_active=True,
                               events=["order.updated"]))
        db.commit()

        response = world.patch(order_id, {"first_name": "Nadia", "total_amount": "2600"},
                               headers=_member("member-a", "سارة"))
        assert response.status_code == 200, response.text
        assert response.json()["first_name"] == "Nadia"

        db.expire_all()
        audit = db.query(AuditLog).filter(AuditLog.action == "order.updated",
                                          AuditLog.resource_id == str(order_id)).one()
        meta = audit.metadata_json
        assert meta["actor_id"] == "member-a" and meta["actor_name"] == "سارة"
        assert meta["changes"]["first_name"] == ["Amina", "Nadia"]
        assert meta["changes"]["total_amount"] == ["2400.00", "2600.00"]
        assert audit.merchant_id == world.merchant.id and audit.environment == "test"
        # Name and total are not scoring inputs.
        assert db.get(Order, order_id).edited_after_scoring is False

        delivery = db.query(WebhookDelivery).filter(WebhookDelivery.event_type == "order.updated").join(
            WebhookEndpoint, WebhookEndpoint.id == WebhookDelivery.endpoint_id).filter(
            WebhookEndpoint.merchant_id == world.merchant.id).one()
        assert delivery.payload["order_id"] == str(order_id)
        assert delivery.payload["environment"] == "test" and delivery.payload["order_status"] == "pending"
        assert delivery.payload["changed"] == ["first_name", "total_amount"]
        assert delivery.payload["external_order_id"] == db.get(Order, order_id).external_order_id

        # An edit that changes nothing writes nothing.
        assert world.patch(order_id, {"first_name": "Nadia"}).status_code == 200
        db.expire_all()
        assert db.query(AuditLog).filter(AuditLog.action == "order.updated",
                                         AuditLog.resource_id == str(order_id)).count() == 1


def test_stop_desk_order_without_desk_id_accepts_name_edit():
    with SessionLocal() as db:
        world = World(db)
        order_id = world.order()
        order = db.get(Order, order_id)
        order.delivery_type, order.stop_desk_id = "stop_desk", None
        db.commit()
        response = world.patch(order_id, {"first_name": "Nadia"})
        assert response.status_code == 200, response.text
        db.expire_all()
        order = db.get(Order, order_id)
        assert order.first_name == "Nadia" and order.delivery_type == "stop_desk" and order.stop_desk_id is None
        # Switching delivery explicitly still needs a desk.
        assert world.patch(order_id, {"delivery_type": "stop_desk", "stop_desk_id": None}).status_code == 422


def test_note_is_not_an_edit_field():
    with SessionLocal() as db:
        world = World(db)
        order_id = world.order()
        assert world.patch(order_id, {"note": "Appeler après 18h"}).status_code == 422


def test_order_without_lines_counts_no_delivery_fee():
    with SessionLocal() as db:
        world = World(db, carrier=True)
        order_id = world.order(items=(), total="5000")
        response = world.patch(order_id, {"items": [{"product_id": str(world.product.id), "quantity": 2,
                                                     "unit_price": "700"}]})
        assert response.status_code == 200, response.text
        assert Decimal(response.json()["total_amount"]) == Decimal("1400")


def test_total_overflow_rejected():
    with SessionLocal() as db:
        world = World(db, carrier=True)
        order_id = world.order(items=(("CAR", 1, "1000"),), total="1400")
        assert world.patch(order_id, {"total_amount": "10000000000"}).status_code == 422
        line_id = db.get(Order, order_id).items[0].id
        huge = world.patch(order_id, {"items": [{"id": str(line_id), "quantity": 10000,
                                                 "unit_price": "9999999.99"}]})
        assert huge.status_code == 422, huge.text
        db.expire_all()
        order = db.get(Order, order_id)
        assert order.total_amount == Decimal("1400.00") and order.items[0].quantity == 1


def test_order_response_carries_street_delivery_type_and_stop_desk():
    with SessionLocal() as db:
        world = World(db)
        order_id = world.order(address="12 rue Didouche")
        body = client.get(f"/api/v1/orders/{order_id}", headers=world.headers).json()
        assert body["address"] == "12 rue Didouche"  # the text the customer typed
        assert body["delivery_type"] == "home" and body["stop_desk_id"] is None
        listed = client.get("/api/v1/orders", headers=world.headers).json()["data"]
        row = next(item for item in listed if item["order_id"] == str(order_id))
        assert row["address"] == "12 rue Didouche" and row["delivery_type"] == "home"

        edited = world.patch(order_id, {"delivery_type": "stop_desk", "stop_desk_id": "ALG-01",
                                        "address": "5 cité 200 logements"})
        assert edited.status_code == 200, edited.text
        body = edited.json()
        assert body["delivery_type"] == "stop_desk" and body["stop_desk_id"] == "ALG-01"
        assert body["address"] == "5 cité 200 logements"
        # Only the commune: the street line comes back unchanged.
        moved = world.patch(order_id, {"commune": "Bab El Oued"}).json()
        assert moved["address"] == "5 cité 200 logements" and moved["commune"] == "Bab El Oued"


def test_workspace_edit_errors_name_the_field():
    with SessionLocal() as db:
        world = World(db)
        order_id = world.order()
        workspace = {"X-Ordium-Workspace": "queue"}
        commune = world.patch(order_id, {"wilaya": "Oran", "commune": "Bab El Oued"}, workspace)
        assert commune.status_code == 422
        assert commune.json()["detail"]["code"] == "invalid" and commune.json()["detail"]["field"] == "commune"
        phone = world.patch(order_id, {"phone": "phone-number"}, workspace)
        assert phone.status_code == 422
        assert phone.json()["detail"] == {"code": "validation_failed", "message": "Request validation failed",
                                          "field": "phone"}
        # Without the workspace header the plain messages stay as they were.
        assert world.patch(order_id, {"wilaya": "Oran", "commune": "Bab El Oued"}).json()["detail"] == \
            "This commune is not in the selected wilaya"
        assert world.patch(order_id, {"phone": "phone-number"}).json()["detail"] == "Request validation failed"
