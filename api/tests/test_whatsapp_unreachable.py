"""One-time WhatsApp "we could not reach you" message after the first manual no-answer (D20)."""
from datetime import datetime, timezone
from uuid import uuid4

import pytest

from app.core.config import settings
from app.db.database import SessionLocal
from app.models.enums import OrderStatus, QueueState
from app.models.merchant import Merchant
from app.models.order import Order
from app.models.whatsapp_message import WhatsAppMessage
from app.services import whatsapp_service
from app.services.confirmation_service import apply_confirmation
from tests.test_whatsapp_confirmation import (
    _button, _create_order, _merchant_key, _signed_post, _webhook, client,
    _whatsapp_settings,  # noqa: F401  (autouse fixture)
)


@pytest.fixture
def template(monkeypatch):
    monkeypatch.setattr(settings, "whatsapp_unreachable_template", "ordium_unreachable")


def _no_answer(headers, order_id, channel="manual_call"):
    response = client.post(f"/api/v1/orders/{order_id}/confirmation-attempts",
                           json={"channel": channel, "outcome": "no_answer"}, headers=headers)
    assert response.status_code == 201, response.text


def _unreachable_rows(db, order_id):
    db.expire_all()
    return db.query(WhatsAppMessage).filter(
        WhatsAppMessage.order_id == order_id, WhatsAppMessage.kind == "unreachable").all()


def test_sent_once_after_first_no_answer(template, monkeypatch):
    db = SessionLocal()
    try:
        _, headers = _merchant_key(db)
        order_id, phone = _create_order(headers)
        assert _unreachable_rows(db, order_id) == []
        _no_answer(headers, order_id)
        rows = _unreachable_rows(db, order_id)
        assert len(rows) == 1
        row = rows[0]
        assert row.status == "queued" and row.template_name == "ordium_unreachable"
        assert row.to_phone == "213" + phone[1:]
        # The confirmation message is a different row and is untouched.
        assert db.query(WhatsAppMessage).filter(
            WhatsAppMessage.order_id == order_id, WhatsAppMessage.kind == "confirmation").count() == 1
        # Second manual no-answer never queues another one.
        _no_answer(headers, order_id)
        assert len(_unreachable_rows(db, order_id)) == 1
        # The database refuses a duplicate even if the code path were bypassed.
        order = db.get(Order, order_id)
        assert whatsapp_service.enqueue_unreachable(db, order, db.get(Merchant, order.merchant_id)) is None
    finally:
        db.close()


def test_not_sent_when_template_unset(monkeypatch):
    monkeypatch.setattr(settings, "whatsapp_unreachable_template", "")
    db = SessionLocal()
    try:
        _, headers = _merchant_key(db)
        order_id, _ = _create_order(headers)
        _no_answer(headers, order_id)
        assert _unreachable_rows(db, order_id) == []
    finally:
        db.close()


def test_not_sent_when_merchant_whatsapp_disabled(template):
    db = SessionLocal()
    try:
        _, headers = _merchant_key(db, enabled=False)
        order_id, _ = _create_order(headers)
        _no_answer(headers, order_id)
        assert _unreachable_rows(db, order_id) == []
    finally:
        db.close()


def test_not_sent_for_automatic_whatsapp_no_answer(template):
    db = SessionLocal()
    try:
        _, headers = _merchant_key(db)
        order_id, _ = _create_order(headers)
        order = db.get(Order, order_id)
        apply_confirmation(db, order, channel="whatsapp", outcome="no_answer",
                           notes="No reply to WhatsApp confirmation", update_status=False)
        db.commit()
        assert _unreachable_rows(db, order_id) == []
    finally:
        db.close()


def test_reply_confirms_and_closes_queue(template, monkeypatch):
    db = SessionLocal()
    try:
        _, headers = _merchant_key(db)
        order_id, _ = _create_order(headers)
        _no_answer(headers, order_id)
        row = _unreachable_rows(db, order_id)[0]
        row.status = "sent"
        row.provider_message_id = f"wamid.out.{uuid4().hex}"
        row.sent_at = datetime.now(timezone.utc)
        db.commit()
        monkeypatch.setattr(whatsapp_service.httpx, "post",
                            lambda *a, **k: type("R", (), {"status_code": 200, "json": lambda self: {"messages": [{"id": "w.t"}]}})())
        response = _signed_post(_webhook(messages=[_button(row, "c:")]))
        assert response.status_code == 200
        db.expire_all()
        order = db.get(Order, order_id)
        assert order.status == OrderStatus.CONFIRMED
        assert order.queue_state == QueueState.CLOSED.value
        db.refresh(row)
        assert row.status == "replied" and row.reply_outcome == "confirmed"
    finally:
        db.close()


def test_unanswered_unreachable_message_is_not_a_no_answer_attempt(template):
    db = SessionLocal()
    try:
        _, headers = _merchant_key(db)
        order_id, _ = _create_order(headers)
        _no_answer(headers, order_id)
        order = db.get(Order, order_id)
        before = order.attempt_count
        row = _unreachable_rows(db, order_id)[0]
        row.status = "sent"
        row.sent_at = datetime(2020, 1, 1, tzinfo=timezone.utc)
        db.commit()
        whatsapp_service.expire_unanswered(db)
        db.commit()
        db.refresh(order)
        db.refresh(row)
        assert row.status == "expired" and order.attempt_count == before
    finally:
        db.close()


def test_enqueue_error_does_not_fail_no_answer(template, monkeypatch):
    from sqlalchemy.exc import OperationalError

    def boom(*a, **k):
        raise OperationalError("insert", {}, Exception("db down"))
    db = SessionLocal()
    try:
        _, headers = _merchant_key(db)
        order_id, _ = _create_order(headers)
        monkeypatch.setattr(whatsapp_service, "WhatsAppMessage", boom)
        _no_answer(headers, order_id)  # asserts 201
        assert _unreachable_rows(db, order_id) == []
    finally:
        db.close()
