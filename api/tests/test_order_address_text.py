"""The customer's own address text is kept on the order (Task 2 of the follow-ups)."""
from uuid import UUID, uuid4

from app.db.database import SessionLocal
from app.models.order import Order
from app.services.order_service import OrderService
from tests.test_order_edit import World, client

TYPED = "  N° 12, Rue Didouche Mourad (près de la pharmacie)  "


def _get(world, order_id):
    response = client.get(f"/api/v1/orders/{order_id}", headers=world.headers)
    assert response.status_code == 200, response.text
    return response.json()


def test_new_order_keeps_typed_address():
    with SessionLocal() as db:
        world = World(db)
        order_id = world.order(address=TYPED)
        stored = db.get(Order, order_id)
        assert stored.address_text == TYPED.strip()
        # The normalized identifier is still the folded form.
        assert "(" not in stored.address_identifier.normalized_address
        assert _get(world, order_id)["address"] == TYPED.strip()


def test_edit_street_updates_address_text():
    with SessionLocal() as db:
        world = World(db)
        order_id = world.order()
        response = world.patch(order_id, {"address": "  Cité 5 Juillet, Bât. B (2e étage)  "})
        assert response.status_code == 200, response.text
        assert response.json()["address"] == "Cité 5 Juillet, Bât. B (2e étage)"
        db.expire_all()
        assert db.get(Order, order_id).address_text == "Cité 5 Juillet, Bât. B (2e étage)"
        # Editing only the commune keeps the typed street text.
        assert world.patch(order_id, {"commune": "Bab El Oued"}).status_code == 200
        db.expire_all()
        assert db.get(Order, order_id).address_text == "Cité 5 Juillet, Bât. B (2e étage)"
        # A punctuation/case-only change folds to the same identifier but the text is still saved.
        assert world.patch(order_id, {"address": "CITE 5 JUILLET - BAT. B 2E ETAGE"}).status_code == 200
        db.expire_all()
        assert db.get(Order, order_id).address_text == "CITE 5 JUILLET - BAT. B 2E ETAGE"


def test_old_order_falls_back_to_normalized_street():
    with SessionLocal() as db:
        world = World(db)
        order_id = world.order(address="12 Rue Didouche")
        stored = db.get(Order, order_id)
        stored.address_text = None  # created before the column existed
        db.commit()
        body = _get(world, order_id)
        assert body["address"] == "12 rue didouche"
        assert body["address"] not in (None, "None")


def test_address_text_isolated_from_identity_matching():
    with SessionLocal() as db:
        world = World(db)
        first = world.order(address="12 Rue Didouche")
        second = world.order(address="12 RUE  DIDOUCHE!!")
        a, b = db.get(Order, first), db.get(Order, second)
        # Different typed text, same identity: hashing still uses the normalized form.
        assert a.address_text != b.address_text
        assert a.address_identifier_id == b.address_identifier_id
        assert OrderService._hash_address(OrderService._normalize_address("12 Rue Didouche", "Sidi M'Hamed", "Alger")) \
            == a.address_identifier.address_hash


def test_store_integration_order_keeps_its_text():
    from app.api.v1.integrations import _ingest
    with SessionLocal() as db:
        world = World(db)
        merchant_id, store_id = world.merchant.id, world.store.id
    payload = {
        "id": f"S-{uuid4().hex[:8]}",
        "total_price": "3000",
        "shipping_address": {
            "first_name": "Amina", "last_name": "Benali", "phone": "0555123456",
            "address1": "Lotissement 20 Août, Villa n°7 (portail vert)", "city": "Bab El Oued", "province": "Alger",
        },
        "line_items": [{"title": "Produit", "quantity": 1, "price": "3000"}],
    }
    result = _ingest(payload, merchant_id, store_id, f"shopify:{uuid4().hex}")
    assert result["accepted"] is True, result
    with SessionLocal() as db:
        order = db.get(Order, UUID(result["order_id"]))
        assert order.address_text == "Lotissement 20 Août, Villa n°7 (portail vert)"


def test_blank_street_edit_is_rejected_and_keeps_text():
    with SessionLocal() as db:
        world = World(db)
        order_id = world.order(address="12 rue Didouche")
        response = world.patch(order_id, {"address": "   "})
        assert response.status_code == 422, response.text
        db.expire_all()
        assert db.get(Order, order_id).address_text == "12 rue Didouche"


def test_text_only_street_edit_is_audited():
    from app.models.audit_log import AuditLog
    with SessionLocal() as db:
        world = World(db)
        order_id = world.order(address="12 rue Didouche")
        assert world.patch(order_id, {"address": "12 RUE DIDOUCHE!"}).status_code == 200
        db.expire_all()
        audit = db.query(AuditLog).filter(AuditLog.action == "order.updated",
                                          AuditLog.resource_id == str(order_id)).one()
        assert audit.metadata_json["changes"]["address"] == ["12 rue Didouche", "12 RUE DIDOUCHE!"]


def test_ai_review_context_uses_address_text():
    from app.services.ai_review.context import _street
    with SessionLocal() as db:
        world = World(db)
        order_id = world.order(address="12 Rue Didouche (pharmacie)")
        order = db.get(Order, order_id)
        assert _street(order, order.address_identifier) == "12 Rue Didouche (pharmacie)"
        order.address_text = None
        assert _street(order, order.address_identifier) == "12 rue didouche pharmacie"
