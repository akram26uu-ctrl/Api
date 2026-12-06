"""Confirmation call-rule settings (D6-D9): bounds and backward compatibility."""
import pytest
from fastapi.testclient import TestClient

from app.db.database import SessionLocal
from app.main import app
from app.models.merchant import Merchant
from tests.test_confirmation_queue import _merchant

client = TestClient(app)
OLD = {"whatsapp_enabled": True, "decisions": ["review"], "auto_update_status": False}


def _put(headers, **extra):
    return client.put("/api/v1/confirmation-settings", json={**OLD, **extra}, headers=headers)


def test_settings_bounds_enforced():
    with SessionLocal() as db:
        _, _, headers = _merchant(db)
    for bad in ({"max_attempts": 0}, {"max_attempts": 11}, {"retry_interval_minutes": 14},
                {"retry_interval_minutes": 1441}, {"call_hours_start": "8:00"}, {"call_hours_end": "24:00"},
                {"call_hours_start": "21:00", "call_hours_end": "08:00"},
                {"call_hours_start": "09:00", "call_hours_end": "09:00"},
                {"call_hours_start": "22:00"},  # end defaults to 21:00 -> end <= start
                {"on_max_attempts": "ignore"}):
        assert _put(headers, **bad).status_code == 422, bad
    good = _put(headers, max_attempts=10, retry_interval_minutes=15, call_hours_start="00:00",
                call_hours_end="23:59", on_max_attempts="cancel")
    assert good.status_code == 200, good.text
    body = client.get("/api/v1/confirmation-settings", headers=headers).json()
    assert (body["max_attempts"], body["retry_interval_minutes"], body["call_hours_start"],
            body["call_hours_end"], body["on_max_attempts"]) == (10, 15, "00:00", "23:59", "cancel")


def test_old_clients_keep_working_and_do_not_reset_rules():
    with SessionLocal() as db:
        merchant, _, headers = _merchant(db)
    defaults = client.get("/api/v1/confirmation-settings", headers=headers).json()
    assert (defaults["max_attempts"], defaults["retry_interval_minutes"], defaults["call_hours_start"],
            defaults["call_hours_end"], defaults["on_max_attempts"]) == (4, 120, "08:00", "21:00", "unreachable")
    assert _put(headers, max_attempts=6, on_max_attempts="cancel").status_code == 200
    assert _put(headers).status_code == 200  # old payload: only the three legacy fields
    with SessionLocal() as db:
        row = db.get(Merchant, merchant.id)
        assert row.confirmation_max_attempts == 6 and row.confirmation_on_max == "cancel"
