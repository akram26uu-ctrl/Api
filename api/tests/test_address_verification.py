"""Delivery location checked against the official wilaya/commune list."""
from datetime import datetime, timezone
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.core.algeria_geo import all_communes, location_mismatch, resolve_wilaya, verify_location
from app.db.database import SessionLocal
from app.main import app
from app.models.enums import MerchantStatus, RiskEventType
from app.models.merchant import Merchant
from app.services.api_key_service import ApiKeyService

client = TestClient(app)

# Typed-data signals are off by default in tests (see conftest).
pytestmark = pytest.mark.first_order_checks


def test_every_wilaya_has_its_communes():
    data = all_communes()
    assert len(data) == 69
    assert sum(len(entry["communes"]) for code, entry in data.items() if int(code) <= 58) == 1541
    assert all(entry["communes"] and entry["name"] and entry["name_ar"] for entry in data.values())
    assert all(c["name"] and c["name_ar"] for entry in data.values() for c in entry["communes"])


@pytest.mark.parametrize("wilaya,commune,level,match", [
    ("Alger", "Bab Ezzouar", "full", "exact"),
    ("الجزائر", "باب الزوار", "full", "exact"),
    ("16", "Bab Ezzouar cite 5 juillet", "full", "contained"),
    ("Blida", "Boufarik centre", "full", "contained"),
    ("Oran", "Senia", "full", "contained"),
    ("Tamanrasset", "Tamanrasset", "full", "exact"),
    ("Alger", "Oran", "partial", "other_wilaya"),
    ("Alger", "zzzzqqq", "partial", "unknown"),
    ("Alger", "", "partial", "missing"),
    ("Narnia", "Bab Ezzouar", "none", "other_wilaya"),
    ("Narnia", "xyzxyz", "none", "unknown"),
])
def test_verify_location(wilaya, commune, level, match):
    result = verify_location(wilaya, commune)
    assert (result["level"], result["commune_match"]) == (level, match), result


def test_typo_is_accepted_as_the_commune():
    result = verify_location("Tizi Ouzou", "Azazgha")
    assert result["level"] == "full" and result["commune"] == "Azazga"


def test_new_wilayas_are_recognised_with_their_parent():
    assert resolve_wilaya("Aflou") == "59"
    assert resolve_wilaya("68") == "68"
    for wilaya, commune in (("Aflou", "Aflou"), ("Laghouat", "Aflou"), ("59", "Aflou"), ("Bou Saada", "Bou Saada"),
                            ("M'sila", "Bou Saada"), ("Barika", "Barika"), ("Batna", "Barika")):
        assert verify_location(wilaya, commune)["level"] == "full", (wilaya, commune)
        assert location_mismatch(wilaya, commune) is None, (wilaya, commune)


def _key(db, scopes=None):
    merchant = Merchant(name="Geo", email=f"geo-{uuid4()}@ordium.local", status=MerchantStatus.ACTIVE)
    db.add(merchant)
    db.flush()
    _, raw = ApiKeyService(db).create_key(merchant=merchant, name="geo", environment="live", scopes=scopes)
    db.commit()
    return {"Authorization": f"Bearer {raw}"}


def _order(headers, **extra):
    body = {
        "external_order_id": f"geo-{uuid4()}", "first_name": "Lina", "last_name": "Mansouri",
        "phone": f"0664{uuid4().int % 10**6:06d}", "wilaya": "Alger", "commune": "Bab Ezzouar",
        "address": "14 Rue des Roses", "total_amount": "4500.00", "currency": "DZD",
    }
    body.update(extra)
    response = client.post("/api/v1/orders", json=body, headers=headers)
    assert response.status_code == 201, response.text
    return response.json()["risk"]


def _events(risk):
    return {e["event_type"]: e for e in risk["events"]}


def test_order_with_a_verified_location_has_no_signal():
    db = SessionLocal()
    try:
        risk = _order(_key(db))
        assert RiskEventType.ADDRESS_UNVERIFIED.value not in _events(risk)
        check = risk["explanation"]["address_verification"]
        assert check["level"] == "full" and check["wilaya_code"] == "16" and check["commune"] == "Bab Ezzouar"
    finally:
        db.close()


def test_unknown_commune_and_unknown_wilaya_are_flagged():
    db = SessionLocal()
    try:
        headers = _key(db)
        risk = _order(headers, commune="Qwzxplace")
        event = _events(risk)[RiskEventType.ADDRESS_UNVERIFIED.value]
        assert event["event_data"]["issue"] == "unknown_commune" and event["score_impact"] == 10
        assert risk["explanation"]["address_verification"]["level"] == "partial"

        risk = _order(headers, wilaya="Atlantis", commune="Qwzxplace")
        assert _events(risk)[RiskEventType.ADDRESS_UNVERIFIED.value]["event_data"]["issue"] == "unknown_wilaya"
        assert risk["explanation"]["address_verification"]["level"] == "none"
    finally:
        db.close()


def test_commune_of_another_wilaya_is_a_mismatch_not_unverified():
    db = SessionLocal()
    try:
        events = _events(_order(_key(db), wilaya="Alger", commune="Es Senia"))
        assert RiskEventType.ADDRESS_UNVERIFIED.value not in events
    finally:
        db.close()


def test_weight_zero_turns_the_signal_off():
    db = SessionLocal()
    try:
        headers = _key(db, scopes=["orders:write", "risk_profile:write"])
        assert client.patch("/api/v1/risk-profile", json={"unverified_address_score": 0}, headers=headers).status_code == 200
        assert RiskEventType.ADDRESS_UNVERIFIED.value not in _events(_order(headers, commune="Qwzxplace"))
    finally:
        db.close()


def test_geo_reference_endpoints():
    db = SessionLocal()
    try:
        headers = _key(db)
        assert client.get("/api/v1/geo/wilayas").status_code == 401
        wilayas = client.get("/api/v1/geo/wilayas", headers=headers).json()["data"]
        assert len(wilayas) == 69 and wilayas[15]["code"] == "16" and wilayas[15]["commune_count"] == 57
        communes = client.get("/api/v1/geo/wilayas/11/communes", headers=headers).json()
        assert {c["name"] for c in communes["data"]} >= {"Tamanrasset"}
        assert client.get("/api/v1/geo/wilayas/99/communes", headers=headers).status_code == 404
        full = client.get("/api/v1/geo/wilayas?include_communes=true", headers=headers).json()["data"]
        assert sum(len(w["communes"]) for w in full if int(w["code"]) <= 58) == 1541
        check = client.get("/api/v1/geo/verify", params={"wilaya": "Oran", "commune": "Senia"}, headers=headers).json()
        assert check["level"] == "full" and check["commune"] == "Es Senia"
    finally:
        db.close()
