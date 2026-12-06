"""Confirmer performance (D19) and cancel-reason metrics."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from fastapi.testclient import TestClient

from app.db.database import SessionLocal
from app.main import app
from app.models.enums import OrderStatus
from app.models.order_confirmation_attempt import OrderConfirmationAttempt
from app.models.order_outcome import OrderOutcome
from tests.test_confirmation_queue import _merchant, _order

client = TestClient(app)
NOW = datetime.now(timezone.utc)


def _attempt(db, order, outcome, actor=None, name=None, channel="manual_call", reason=None,
             upsell=None, handle=None, ago=timedelta(hours=1)):
    db.add(OrderConfirmationAttempt(
        order_id=order.id, merchant_id=order.merchant_id, store_id=order.store_id, environment=order.environment,
        channel=channel, outcome=outcome, actor_id=actor, actor_name=name, reason_code=reason,
        upsell_amount=Decimal(upsell) if upsell is not None else None, handle_seconds=handle,
        created_at=NOW - ago))


def _rows(headers, **params):
    response = client.get("/api/v1/order-confirmations/agents", params=params, headers=headers)
    assert response.status_code == 200, response.text
    return {row["actor_id"]: row for row in response.json()["data"]}


def test_agent_rates_use_only_that_agents_orders():
    with SessionLocal() as db:
        merchant, _, headers = _merchant(db)
        _, _, other_headers = _merchant(db)
        for i in range(3):
            _attempt(db, _order(db, merchant), "confirmed", "m1", "Old name" if i == 0 else "Sara",
                     upsell="500.50" if i == 0 else None, handle=60 + 60 * (i == 0))
        _attempt(db, _order(db, merchant), "cancelled", "m1", "Sara", reason="changed_mind")
        _attempt(db, _order(db, merchant), "no_answer", "m1", "Sara")
        _attempt(db, _order(db, merchant), "contact_started", "m1", "Sara")
        _attempt(db, _order(db, merchant), "confirmed", "m2", "Omar")
        _attempt(db, _order(db, merchant), "confirmed", "api_key:abc")
        _attempt(db, _order(db, merchant), "wrong_number", "api_key:def", reason="wrong_number")
        _attempt(db, _order(db, merchant), "confirmed", channel="whatsapp")
        _attempt(db, _order(db, merchant), "confirmed", "m1", "Sara", ago=timedelta(days=60))
        db.commit()
    rows = _rows(headers)
    m1 = rows["m1"]
    assert (m1["calls"], m1["confirmed"], m1["cancelled"]) == (5, 3, 1)
    assert m1["confirm_rate"] == 0.75 and m1["actor_name"] == "Sara"
    assert m1["upsell_total"] == 500.5 and m1["avg_handle_seconds"] == 80.0
    assert rows["m2"]["confirm_rate"] == 1.0 and rows["m2"]["avg_handle_seconds"] is None
    assert rows["api"]["calls"] == 2 and rows["api"]["confirm_rate"] == 0.5
    assert rows["whatsapp"]["calls"] == 1
    assert _rows(other_headers) == {}
    assert _rows(headers, preset="last_90_days")["m1"]["confirmed"] == 4
    assert client.get("/api/v1/order-confirmations/agents", params={"preset": "nope"}, headers=headers).status_code == 422


def test_zero_resolved_gives_null_rates():
    with SessionLocal() as db:
        merchant, _, headers = _merchant(db)
        _attempt(db, _order(db, merchant), "no_answer", "m1", "Sara")
        db.commit()
    row = _rows(headers)["m1"]
    assert row["confirm_rate"] is None and row["delivered_of_confirmed_rate"] is None


def test_delivered_rate_counts_outcomes():
    with SessionLocal() as db:
        merchant, _, headers = _merchant(db)
        for status in ("delivered", "delivered", "returned", None):
            order = _order(db, merchant, status=OrderStatus.CONFIRMED)
            _attempt(db, order, "confirmed", "m1", "Sara")
            if status:
                db.add(OrderOutcome(order_id=order.id, outcome_status=status))
        db.commit()
    row = _rows(headers)["m1"]
    assert row["confirmed"] == 4
    assert row["delivered_of_confirmed_rate"] == round(2 / 3, 4)  # order without outcome is excluded


def test_cancel_reason_breakdown():
    with SessionLocal() as db:
        merchant, _, headers = _merchant(db)
        _attempt(db, _order(db, merchant), "cancelled", "m1", reason="price_too_high")
        _attempt(db, _order(db, merchant), "cancelled", "m1", reason="price_too_high")
        _attempt(db, _order(db, merchant), "cancelled", "m1", reason="never_ordered")
        _attempt(db, _order(db, merchant), "wrong_number", "m1", reason="wrong_number")
        _attempt(db, _order(db, merchant), "duplicate", "m1")
        _attempt(db, _order(db, merchant), "no_answer", "m1", reason="unreachable")
        _attempt(db, _order(db, merchant), "no_answer", "m1")
        _attempt(db, _order(db, merchant), "confirmed", "m1")
        db.commit()
    body = client.get("/api/v1/order-confirmations/cancel-reasons", headers=headers).json()
    data = body["data"]
    assert data["price_too_high"] == 2 and data["never_ordered"] == 1
    assert data["wrong_number"] == 1 and data["duplicate"] == 1 and data["unreachable"] == 1
    assert data["changed_mind"] == 0 and data["other"] == 0 and len(data) == 11
    assert body["total"] == 6
