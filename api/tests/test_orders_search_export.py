"""Order search by phone / full name, and the CSV export of the filtered list."""
import csv
import io
from uuid import uuid4

from fastapi.testclient import TestClient

from app.db.database import SessionLocal
from app.main import app
from app.models.enums import MerchantStatus
from app.models.merchant import Merchant
from app.services.api_key_service import ApiKeyService

client = TestClient(app)


def _merchant_headers(scopes=("orders:read", "orders:write")):
    db = SessionLocal()
    try:
        merchant = Merchant(name="Search", email=f"search-{uuid4()}@ordium.local", status=MerchantStatus.ACTIVE)
        db.add(merchant)
        db.flush()
        _, raw = ApiKeyService(db).create_key(merchant=merchant, name="s", environment="live", scopes=list(scopes))
        db.commit()
        return {"Authorization": f"Bearer {raw}"}
    finally:
        db.close()


def _create(headers, **overrides):
    payload = {
        "external_order_id": f"S-{uuid4().hex[:8]}", "first_name": "Amine", "last_name": "Benali",
        "phone": "0555123456", "wilaya": "Oran", "commune": "Oran", "address": "1 Rue",
        "total_amount": "3000.00", "currency": "DZD",
    }
    payload.update(overrides)
    response = client.post("/api/v1/orders", json=payload, headers=headers)
    assert response.status_code == 201, response.text
    return response.json()["order_id"]


def _search(headers, term):
    response = client.get("/api/v1/orders", params={"search": term}, headers=headers)
    assert response.status_code == 200, response.text
    return {order["order_id"] for order in response.json()["data"]}


def test_search_matches_phone_in_any_common_format():
    headers = _merchant_headers()
    target = _create(headers, phone="0661987654", first_name="Karim", last_name="Haddad")
    other = _create(headers, phone="0555000111")
    for term in ("0661987654", "+213 661 98 76 54", "661-987", "٠٦٦١٩٨٧٦٥٤"):
        found = _search(headers, term)
        assert target in found, term
        assert other not in found, term


def test_search_matches_full_name():
    headers = _merchant_headers()
    target = _create(headers, first_name="Yacine", last_name="Mansouri", phone="0770111222")
    other = _create(headers, first_name="Yacine", last_name="Other", phone="0770333444")
    assert _search(headers, "Yacine Mansouri") == {target}
    assert {target, other} <= _search(headers, "Yacine")


def test_search_is_scoped_to_merchant():
    first = _merchant_headers()
    second = _merchant_headers()
    _create(first, phone="0699555444")
    assert _search(second, "0699555444") == set()


def _export(headers, **params):
    response = client.get("/api/v1/orders/export", params=params, headers=headers)
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("text/csv")
    text = response.content.decode("utf-8")
    assert text.startswith("﻿")
    return response, list(csv.DictReader(io.StringIO(text[1:])))


def test_export_returns_filtered_orders_as_csv():
    headers = _merchant_headers()
    _create(headers, external_order_id="EXP-1", first_name="سارة", last_name="بن علي", phone="0550101010")
    _create(headers, external_order_id="EXP-2", phone="0550202020")
    response, rows = _export(headers)
    assert {row["order_number"] for row in rows} == {"EXP-1", "EXP-2"}
    assert response.headers["x-ordium-export-truncated"] == "false"
    assert "attachment" in response.headers["content-disposition"]
    arabic = next(row for row in rows if row["order_number"] == "EXP-1")
    assert arabic["customer_name"] == "سارة بن علي"
    assert arabic["phone"] == "0550101010"
    assert arabic["wilaya"]
    assert arabic["decision"] in {"ALLOW", "REVIEW", "REJECT"}
    assert arabic["risk_score"].isdigit()

    _, searched = _export(headers, search="0550202020")
    assert [row["order_number"] for row in searched] == ["EXP-2"]


def test_export_neutralises_spreadsheet_formulas():
    headers = _merchant_headers()
    _create(headers, external_order_id="EXP-F", first_name="=HYPERLINK(1)", last_name="X", phone="0550303030")
    _, rows = _export(headers)
    assert rows[0]["customer_name"].startswith("'=")


def test_export_requires_read_scope_and_validates_filters():
    headers = _merchant_headers(scopes=("orders:write",))
    assert client.get("/api/v1/orders/export", headers=headers).status_code == 403
    readable = _merchant_headers()
    assert client.get("/api/v1/orders/export", params={"status": "bogus"}, headers=readable).status_code == 422
