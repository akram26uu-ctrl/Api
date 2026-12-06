"""Merchant phone block/trust lists and their effect on order decisions."""
from uuid import UUID, uuid4

from fastapi.testclient import TestClient

from app.db.database import SessionLocal
from app.main import app
from app.models.enums import MerchantStatus
from app.models.merchant import Merchant
from app.models.risk_assessment import RiskAssessment
from app.services.api_key_service import ApiKeyService
from app.services.risk_service import RiskService

client = TestClient(app)
SCOPES = ["orders:read", "orders:write", "risk_profile:read", "risk_profile:write"]


def _merchant(shadow=False):
    db = SessionLocal()
    try:
        merchant = Merchant(name="Lists", email=f"lists-{uuid4()}@ordium.local", status=MerchantStatus.ACTIVE, is_shadow_mode_enabled=shadow)
        db.add(merchant)
        db.flush()
        _, live = ApiKeyService(db).create_key(merchant=merchant, name="live", environment="live", scopes=SCOPES)
        _, test = ApiKeyService(db).create_key(merchant=merchant, name="test", environment="test", scopes=SCOPES)
        db.commit()
        return {"Authorization": f"Bearer {live}"}, {"Authorization": f"Bearer {test}"}
    finally:
        db.close()


def _order(headers, phone):
    payload = {
        "external_order_id": f"L-{uuid4().hex[:8]}", "first_name": "Nadia", "last_name": "Kaci",
        "phone": phone, "wilaya": "Oran", "commune": "Oran", "address": "1 Rue",
        "total_amount": "3000.00", "currency": "DZD",
    }
    response = client.post("/api/v1/orders", json=payload, headers=headers)
    assert response.status_code == 201, response.text
    return response.json()


def _events(order_id):
    db = SessionLocal()
    try:
        assessment = db.query(RiskAssessment).filter(RiskAssessment.order_id == UUID(order_id)).one()
        return assessment.score, assessment.decision.value, {e.event_type.value: e.score_impact for e in assessment.events}
    finally:
        db.close()


def test_blocked_phone_is_rejected_with_explained_signal():
    live, _ = _merchant()
    created = client.post("/api/v1/phone-lists", json={"phone": "+213 555 44 33 22", "list_type": "block", "note": "رفض 3 طرود"}, headers=live)
    assert created.status_code == 201, created.text
    assert created.json()["phone"] == "0555443322"

    order = _order(live, "0555443322")
    score, decision, events = _events(order["order_id"])
    assert decision == "reject"
    assert "phone_blocklisted" in events
    # Stored events replay to the same score, so backtests agree with production.
    assert RiskService.score_event_impacts(events.items()) == score == 100

    other = _order(live, "0555000999")
    assert "phone_blocklisted" not in _events(other["order_id"])[2]


def test_trusted_phone_is_allowed_with_score_zero():
    live, _ = _merchant()
    assert client.post("/api/v1/phone-lists", json={"phone": "0661223344", "list_type": "trust"}, headers=live).status_code == 201
    order = _order(live, "0661223344")
    score, decision, events = _events(order["order_id"])
    assert (score, decision) == (0, "allow")
    assert "phone_trustlisted" in events
    assert RiskService.score_event_impacts(events.items()) == 0


def test_phone_moves_between_lists_and_can_be_removed():
    live, _ = _merchant()
    first = client.post("/api/v1/phone-lists", json={"phone": "0770001122", "list_type": "block"}, headers=live).json()
    moved = client.post("/api/v1/phone-lists", json={"phone": "0770001122", "list_type": "trust", "note": "زبون معروف"}, headers=live)
    assert moved.status_code == 200
    assert moved.json()["id"] == first["id"] and moved.json()["list_type"] == "trust"

    listed = client.get("/api/v1/phone-lists", headers=live).json()
    assert listed["total"] == 1
    assert client.get("/api/v1/phone-lists", params={"list_type": "block"}, headers=live).json()["total"] == 0
    assert client.get("/api/v1/phone-lists", params={"search": "0011"}, headers=live).json()["total"] == 1
    assert client.get("/api/v1/phone-lists/lookup", params={"phone": "+213770001122"}, headers=live).json()["id"] == first["id"]

    assert client.delete(f"/api/v1/phone-lists/{first['id']}", headers=live).status_code == 204
    assert client.get("/api/v1/phone-lists/lookup", params={"phone": "0770001122"}, headers=live).json() is None
    assert client.delete(f"/api/v1/phone-lists/{first['id']}", headers=live).status_code == 404


def test_lists_are_merchant_wide_and_written_only_with_live_key():
    live, test = _merchant()
    assert client.post("/api/v1/phone-lists", json={"phone": "0550112233", "list_type": "block"}, headers=test).status_code == 403
    client.post("/api/v1/phone-lists", json={"phone": "0550112233", "list_type": "block"}, headers=live)
    # TEST reads the same merchant-wide list and its orders obey it.
    assert client.get("/api/v1/phone-lists", headers=test).json()["total"] == 1
    assert _events(_order(test, "0550112233")["order_id"])[1] == "reject"


def test_lists_are_isolated_between_merchants():
    first, _ = _merchant()
    second, _ = _merchant()
    entry = client.post("/api/v1/phone-lists", json={"phone": "0699887766", "list_type": "block"}, headers=first).json()
    assert client.get("/api/v1/phone-lists", headers=second).json()["total"] == 0
    assert client.delete(f"/api/v1/phone-lists/{entry['id']}", headers=second).status_code == 404
    assert "phone_blocklisted" not in _events(_order(second, "0699887766")["order_id"])[2]


def test_rejects_invalid_phone_and_list_type():
    live, _ = _merchant()
    assert client.post("/api/v1/phone-lists", json={"phone": "12345", "list_type": "block"}, headers=live).status_code == 422
    assert client.post("/api/v1/phone-lists", json={"phone": "0555443322", "list_type": "maybe"}, headers=live).status_code == 422


def test_shadow_mode_still_softens_a_blocked_phone_to_review():
    live, _ = _merchant(shadow=True)
    client.post("/api/v1/phone-lists", json={"phone": "0555121212", "list_type": "block"}, headers=live)
    score, decision, events = _events(_order(live, "0555121212")["order_id"])
    assert (score, decision) == (100, "review")
    assert "phone_blocklisted" in events
