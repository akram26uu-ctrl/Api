"""Outcome rules, cancel reasons and retry/callback scheduling (apply_confirmation)."""
from datetime import datetime, timedelta, timezone
from uuid import uuid4
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient

from app.core.outcomes import is_bad_outcome
from app.db.database import SessionLocal
from app.main import app
from app.models.address_identifier import AddressIdentifier
from app.models.customer import Customer
from app.models.enums import MerchantStatus, OrderStatus
from app.models.merchant import Merchant
from app.models.order import Order
from app.models.phone_identifier import PhoneIdentifier
from app.services.api_key_service import ApiKeyService
from app.services.confirmation_schedule import next_call_window
from app.services.confirmation_service import Actor, apply_confirmation

client = TestClient(app)
ALG = ZoneInfo("Africa/Algiers")


def _alg(year, month, day, hour, minute=0) -> datetime:
    return datetime(year, month, day, hour, minute, tzinfo=ALG)


def _utc(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _order(db, **merchant_fields) -> Order:
    merchant = Merchant(name="R", email=f"r-{uuid4()}@ordium.local", status=MerchantStatus.ACTIVE, **merchant_fields)
    customer = Customer(first_name="T", last_name="U", normalized_name="t u")
    phone = PhoneIdentifier(phone=f"0555{uuid4().int % 10**6:06d}")
    address = AddressIdentifier(normalized_address="1 a", wilaya="Algiers", commune="Algiers", address_hash=uuid4().hex * 2)
    db.add_all([merchant, customer, phone, address])
    db.flush()
    order = Order(
        merchant_id=merchant.id, customer_id=customer.id, phone_identifier_id=phone.id,
        address_identifier_id=address.id, external_order_id=f"R-{uuid4().hex[:8]}", status=OrderStatus.PENDING,
        total_amount=5000, currency="DZD", first_name="T", last_name="U",
        environment="live", data_origin="real",
    )
    db.add(order)
    db.flush()
    return order


def _api_order(db):
    merchant = Merchant(name="RA", email=f"ra-{uuid4()}@ordium.local", status=MerchantStatus.ACTIVE)
    db.add(merchant)
    db.flush()
    _, raw_key = ApiKeyService(db).create_key(merchant, "Rules", "test", ["orders:read", "orders:write"])
    db.commit()
    headers = {"Authorization": f"Bearer {raw_key}"}
    created = client.post("/api/v1/orders", json={
        "external_order_id": f"rules-{uuid4()}",
        "first_name": "Test", "last_name": "Buyer", "phone": "0555000033",
        "wilaya": "Algiers", "commune": "Algiers", "address": "Test street",
        "total_amount": "3000.00", "currency": "DZD",
    }, headers=headers)
    assert created.status_code == 201, created.text
    return created.json()["order_id"], headers


def _post(order_id, headers, **body):
    return client.post(f"/api/v1/orders/{order_id}/confirmation-attempts",
                       json={"channel": "manual_call", **body}, headers=headers)


def test_next_call_window_inside_hours_is_unchanged():
    at = _alg(2026, 11, 26, 15)
    assert next_call_window(at, "08:00", "21:00") == at.astimezone(timezone.utc)
    early = next_call_window(_alg(2026, 11, 26, 6, 30), "08:00", "21:00")
    assert early == _alg(2026, 11, 26, 8).astimezone(timezone.utc)
    assert early.tzinfo == timezone.utc


def test_no_answer_schedules_retry_after_interval():
    db = SessionLocal()
    try:
        order = _order(db)
        order.claimed_by, order.claimed_until = "owner", datetime.now(timezone.utc) + timedelta(minutes=10)
        now = _alg(2026, 11, 26, 10)
        attempt = apply_confirmation(db, order, channel="manual_call", outcome="no_answer", now=now)
        assert order.queue_state == "scheduled"
        assert order.attempt_count == 1
        assert _utc(order.callback_at) == _alg(2026, 11, 26, 12).astimezone(timezone.utc)
        assert _utc(order.last_attempt_at) == now.astimezone(timezone.utc)
        assert order.claimed_by is None and order.claimed_until is None
        assert order.status == OrderStatus.PENDING
        assert _utc(attempt.callback_at) == _utc(order.callback_at)
    finally:
        db.rollback()
        db.close()


def test_callback_outside_call_hours_moves_to_next_window():
    db = SessionLocal()
    try:
        order = _order(db)
        apply_confirmation(db, order, channel="manual_call", outcome="callback",
                           callback_at=_alg(2026, 11, 27, 22, 30), now=_alg(2026, 11, 26, 10))
        assert order.queue_state == "scheduled"
        assert _utc(order.callback_at) == _alg(2026, 11, 28, 8).astimezone(timezone.utc)
    finally:
        db.rollback()
        db.close()


def test_fourth_no_answer_marks_unreachable():
    db = SessionLocal()
    try:
        order = _order(db)
        now = _alg(2026, 11, 26, 9)
        for i in range(4):
            apply_confirmation(db, order, channel="manual_call", outcome="no_answer", now=now + timedelta(hours=2 * i))
        assert order.attempt_count == 4
        assert order.queue_state == "unreachable"
        assert order.status == OrderStatus.PENDING
        assert order.callback_at is None
    finally:
        db.rollback()
        db.close()


def test_fourth_no_answer_cancels_when_merchant_chose_cancel():
    db = SessionLocal()
    try:
        order = _order(db, confirmation_on_max="cancel")
        now = _alg(2026, 11, 26, 9)
        attempts = [apply_confirmation(db, order, channel="manual_call", outcome="no_answer",
                                       now=now + timedelta(hours=2 * i)) for i in range(4)]
        assert order.status == OrderStatus.CANCELLED
        assert order.queue_state == "closed"
        assert attempts[-1].reason_code == "unreachable"
        assert attempts[0].reason_code is None
        assert is_bad_outcome("cancelled", "unreachable") is True
    finally:
        db.rollback()
        db.close()


def test_cancel_without_reason_legacy_client_is_accepted():
    """The deployed dashboard and API clients cancel without a reason (no workspace
    header): 201, stored reason None. Values outside D2 still fail."""
    from uuid import UUID
    from app.models.order_confirmation_attempt import OrderConfirmationAttempt
    db = SessionLocal()
    try:
        order_id, headers = _api_order(db)
        response = _post(order_id, headers, outcome="cancelled", reason_code="unreachable")
        assert response.status_code == 422, response.text
        response = _post(order_id, headers, outcome="cancelled", reason_code="nonsense")
        assert response.status_code == 422, response.text
        response = _post(order_id, headers, outcome="cancelled")
        assert response.status_code == 201, response.text
        assert response.json()["reason_code"] is None
        db.expire_all()
        order = db.get(Order, UUID(order_id))
        assert order.status == OrderStatus.CANCELLED and order.queue_state == "closed"
        attempt = db.query(OrderConfirmationAttempt).filter_by(order_id=order.id).one()
        assert attempt.reason_code is None
        # Metrics map a missing reason to "other".
        reasons = client.get("/api/v1/order-confirmations/cancel-reasons", headers=headers).json()
        assert reasons["data"]["other"] == 1 and reasons["total"] == 1, reasons
    finally:
        db.rollback()
        db.close()


def test_cancel_without_reason_in_workspace_is_rejected():
    """X-Ordium-Workspace: queue must send a D2 reason: 422 with structured detail."""
    from uuid import UUID
    from app.models.order_confirmation_attempt import OrderConfirmationAttempt
    db = SessionLocal()
    try:
        order_id, headers = _api_order(db)
        ws = {**headers, "X-Ordium-Workspace": "queue"}
        response = _post(order_id, ws, outcome="cancelled")
        assert response.status_code == 422, response.text
        assert response.json()["detail"]["code"] == "reason_required"
        response = _post(order_id, ws, outcome="cancelled", reason_code="unreachable")
        assert response.status_code == 422, response.text
        db.expire_all()
        assert db.get(Order, UUID(order_id)).status == OrderStatus.PENDING
        response = _post(order_id, ws, outcome="cancelled", reason_code="price_too_high", handle_seconds=37)
        assert response.status_code == 201, response.text
        db.expire_all()
        order = db.get(Order, UUID(order_id))
        assert order.status == OrderStatus.CANCELLED and order.queue_state == "closed"
        attempt = db.query(OrderConfirmationAttempt).filter_by(order_id=order.id).one()
        assert attempt.reason_code == "price_too_high" and attempt.handle_seconds == 37
    finally:
        db.rollback()
        db.close()


def test_wrong_number_cancels_and_counts_bad(monkeypatch):
    from app.services.shipping_service import ShippingService
    calls = []
    monkeypatch.setattr(ShippingService, "on_cancelled", lambda self, order: calls.append(order.id))
    db = SessionLocal()
    try:
        order = _order(db)
        order.claimed_by = "member-1"
        attempt = apply_confirmation(db, order, channel="manual_call", outcome="wrong_number",
                                     actor=Actor(id="member-1", name="Sara"))
        assert order.status == OrderStatus.CANCELLED
        assert order.queue_state == "closed" and order.claimed_by is None
        assert attempt.reason_code == "wrong_number"
        assert attempt.actor_id == "member-1" and attempt.actor_name == "Sara"
        assert calls == [order.id]
        assert is_bad_outcome("cancelled", "wrong_number") is True

        dup = _order(db)
        attempt = apply_confirmation(db, dup, channel="manual_call", outcome="duplicate")
        assert dup.status == OrderStatus.CANCELLED and attempt.reason_code == "duplicate"
        assert is_bad_outcome("cancelled", "duplicate") is False
    finally:
        db.rollback()
        db.close()


def test_callback_does_not_increment_attempts():
    db = SessionLocal()
    try:
        order = _order(db)
        now = _alg(2026, 11, 26, 10)
        apply_confirmation(db, order, channel="manual_call", outcome="callback",
                           callback_at=now + timedelta(hours=3), now=now)
        assert order.attempt_count == 0
        assert order.queue_state == "scheduled"
        assert _utc(order.callback_at) == (now + timedelta(hours=3)).astimezone(timezone.utc)
    finally:
        db.rollback()
        db.close()


def test_postponed_beyond_60_days_rejected():
    db = SessionLocal()
    try:
        order_id, headers = _api_order(db)
        far = (datetime.now(timezone.utc) + timedelta(days=61)).isoformat()
        assert _post(order_id, headers, outcome="postponed", callback_at=far).status_code == 422
        assert _post(order_id, headers, outcome="postponed").status_code == 422
        too_far_callback = (datetime.now(timezone.utc) + timedelta(days=15)).isoformat()
        assert _post(order_id, headers, outcome="callback", callback_at=too_far_callback).status_code == 422
        past = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
        assert _post(order_id, headers, outcome="callback", callback_at=past).status_code == 422
        ok = (datetime.now(timezone.utc) + timedelta(days=30)).isoformat()
        response = _post(order_id, headers, outcome="postponed", callback_at=ok)
        assert response.status_code == 201, response.text
        db.expire_all()
        order = db.get(Order, __import__("uuid").UUID(order_id))
        assert order.status == OrderStatus.PENDING and order.queue_state == "scheduled"
        assert order.callback_at is not None
    finally:
        db.rollback()
        db.close()


def test_existing_four_outcomes_still_work():
    db = SessionLocal()
    try:
        # WhatsApp-style calls: no actor, no reason, no callback_at.
        confirmed = _order(db)
        apply_confirmation(db, confirmed, channel="whatsapp", outcome="confirmed", notify=True)
        assert confirmed.status == OrderStatus.CONFIRMED and confirmed.queue_state == "closed"

        cancelled = _order(db)
        attempt = apply_confirmation(db, cancelled, channel="whatsapp", outcome="cancelled", notify=True)
        assert cancelled.status == OrderStatus.CANCELLED and cancelled.queue_state == "closed"
        assert attempt.reason_code is None and attempt.actor_id is None

        review = _order(db)
        review.claimed_by = "owner"
        apply_confirmation(db, review, channel="whatsapp", outcome="needs_review", update_status=False, notify=True)
        assert review.status == OrderStatus.PENDING and review.queue_state == "open"
        assert review.claimed_by is None and review.last_attempt_at is not None

        silent = _order(db)
        apply_confirmation(db, silent, channel="whatsapp", outcome="no_answer", update_status=False)
        assert silent.status == OrderStatus.PENDING and silent.attempt_count == 1
        assert silent.queue_state == "scheduled"

        # Merchant opted out of automatic status updates: nothing closes.
        manual = _order(db)
        apply_confirmation(db, manual, channel="whatsapp", outcome="cancelled", update_status=False)
        assert manual.status == OrderStatus.PENDING and manual.queue_state == "open"
    finally:
        db.rollback()
        db.close()

    db = SessionLocal()
    try:
        order_id, headers = _api_order(db)
        for outcome in ("no_answer", "confirmed"):
            response = _post(order_id, headers, outcome=outcome, notes="legacy")
            assert response.status_code == 201, response.text
    finally:
        db.rollback()
        db.close()


def test_legacy_callback_requested_schedules_without_callback_at():
    db = SessionLocal()
    try:
        order = _order(db)
        now = _alg(2026, 11, 26, 20)
        attempt = apply_confirmation(db, order, channel="manual_call", outcome="callback_requested", now=now)
        assert attempt.outcome == "callback_requested"
        assert order.queue_state == "scheduled" and order.attempt_count == 0
        # 20:00 + 120 min = 22:00, outside hours -> 08:00 next day.
        assert _utc(order.callback_at) == _alg(2026, 11, 27, 8).astimezone(timezone.utc)
    finally:
        db.rollback()
        db.close()

    db = SessionLocal()
    try:
        order_id, headers = _api_order(db)
        response = _post(order_id, headers, outcome="callback_requested")
        assert response.status_code == 201, response.text
        assert response.json()["outcome"] == "callback_requested"
    finally:
        db.rollback()
        db.close()


def test_legacy_contact_started_has_no_queue_effect():
    db = SessionLocal()
    try:
        order = _order(db)
        order.claimed_by = "owner"
        now = _alg(2026, 11, 26, 11)
        apply_confirmation(db, order, channel="manual_call", outcome="contact_started", now=now)
        assert order.status == OrderStatus.PENDING
        assert order.queue_state == "open" and order.attempt_count == 0
        assert order.callback_at is None and order.claimed_by == "owner"
        # A call click is not an attempt: it must not move the order in the retry order.
        assert order.last_attempt_at is None
        apply_confirmation(db, order, channel="manual_call", outcome="no_answer", now=now)
        apply_confirmation(db, order, channel="manual_call", outcome="contact_started",
                           now=now + timedelta(hours=3))
        assert _utc(order.last_attempt_at) == now.astimezone(timezone.utc)
    finally:
        db.rollback()
        db.close()

    db = SessionLocal()
    try:
        order_id, headers = _api_order(db)
        assert _post(order_id, headers, outcome="contact_started").status_code == 201
    finally:
        db.rollback()
        db.close()


def test_confirmed_order_ignores_late_whatsapp_no_answer():
    db = SessionLocal()
    try:
        order = _order(db)
        apply_confirmation(db, order, channel="manual_call", outcome="confirmed")
        assert order.queue_state == "closed"
        now = _alg(2026, 11, 26, 10)
        attempt = apply_confirmation(db, order, channel="whatsapp", outcome="no_answer",
                                     update_status=False, now=now)
        assert order.status == OrderStatus.CONFIRMED
        assert order.queue_state == "closed" and order.attempt_count == 0 and order.callback_at is None
        assert attempt.outcome == "no_answer" and attempt.callback_at is None
        assert _utc(order.last_attempt_at) == now.astimezone(timezone.utc)
    finally:
        db.rollback()
        db.close()


def test_cancelled_order_stays_closed_on_needs_review():
    db = SessionLocal()
    try:
        order = _order(db)
        apply_confirmation(db, order, channel="manual_call", outcome="cancelled", reason_code="other")
        apply_confirmation(db, order, channel="whatsapp", outcome="needs_review", update_status=False)
        apply_confirmation(db, order, channel="manual_call", outcome="no_answer")
        assert order.status == OrderStatus.CANCELLED
        assert order.queue_state == "closed" and order.attempt_count == 0
    finally:
        db.rollback()
        db.close()


def test_whatsapp_expiry_reaching_limit_honours_cancel_setting(monkeypatch):
    from app.services import confirmation_service
    kinds = []
    monkeypatch.setattr(confirmation_service, "notify_merchant",
                        lambda db, **kw: kinds.append((kw["kind"], kw["title"])))
    db = SessionLocal()
    try:
        order = _order(db, confirmation_on_max="cancel", confirmation_max_attempts=2)
        now = _alg(2026, 11, 26, 9)
        apply_confirmation(db, order, channel="whatsapp", outcome="no_answer", update_status=False, now=now)
        assert order.status == OrderStatus.PENDING and order.queue_state == "scheduled"
        last = apply_confirmation(db, order, channel="whatsapp", outcome="no_answer",
                                  update_status=False, now=now + timedelta(hours=2))
        assert order.status == OrderStatus.CANCELLED and order.queue_state == "closed"
        assert last.reason_code == "unreachable"
        assert kinds == [("order.confirmation.unreachable_cancelled", "Order cancelled after unanswered calls")]
    finally:
        db.rollback()
        db.close()


def test_naive_callback_at_is_rejected():
    db = SessionLocal()
    try:
        order_id, headers = _api_order(db)
        naive = (datetime.now(timezone.utc) + timedelta(days=1)).replace(tzinfo=None).isoformat()
        assert _post(order_id, headers, outcome="callback", callback_at=naive).status_code == 422
    finally:
        db.rollback()
        db.close()


def test_webhook_and_response_include_reason_and_callback(monkeypatch):
    from app.services.webhook_service import WebhookService
    payloads = []
    original = WebhookService.enqueue

    def capture(self, merchant_id, environment, event_type, payload, store_id=None):
        payloads.append((event_type, payload))
        return original(self, merchant_id, environment, event_type, payload, store_id=store_id)

    monkeypatch.setattr(WebhookService, "enqueue", capture)
    db = SessionLocal()
    try:
        order_id, headers = _api_order(db)
        when = (datetime.now(timezone.utc) + timedelta(days=2)).replace(hour=10, minute=0, second=0, microsecond=0)
        response = _post(order_id, headers, outcome="callback", callback_at=when.isoformat())
        assert response.status_code == 201, response.text
        body = response.json()
        assert body["reason_code"] is None and body["callback_at"] is not None
        _, payload = [p for p in payloads if p[0] == "order.confirmation.updated"][-1]
        assert payload["reason_code"] is None
        assert datetime.fromisoformat(payload["callback_at"]) == when

        response = _post(order_id, headers, outcome="cancelled", reason_code="delivery_fee")
        assert response.status_code == 201, response.text
        assert response.json()["reason_code"] == "delivery_fee" and response.json()["callback_at"] is None
        _, payload = [p for p in payloads if p[0] == "order.confirmation.updated"][-1]
        assert payload["reason_code"] == "delivery_fee" and payload["callback_at"] is None
    finally:
        db.rollback()
        db.close()


def test_whatsapp_expiry_keeps_later_agreed_callback():
    db = SessionLocal()
    try:
        order = _order(db)
        now = _alg(2026, 11, 26, 10)
        agreed = _alg(2026, 11, 29, 10)
        apply_confirmation(db, order, channel="manual_call", outcome="callback", callback_at=agreed, now=now)
        attempt = apply_confirmation(db, order, channel="whatsapp", outcome="no_answer",
                                     update_status=False, now=now + timedelta(minutes=5))
        assert attempt.outcome == "no_answer" and attempt.callback_at is None
        assert order.queue_state == "scheduled" and order.attempt_count == 0
        assert _utc(order.callback_at) == agreed.astimezone(timezone.utc)
    finally:
        db.rollback()
        db.close()


def test_whatsapp_expiry_never_cancels_a_postponed_order():
    db = SessionLocal()
    try:
        # Worst case: one attempt allowed and D9 cancel - still no effect after a postponement.
        order = _order(db, confirmation_on_max="cancel", confirmation_max_attempts=1)
        now = _alg(2026, 11, 26, 10)
        apply_confirmation(db, order, channel="manual_call", outcome="postponed",
                           callback_at=_alg(2026, 11, 27, 10), now=now)
        # The postponement is already due (earlier than the retry) - the latest manual
        # result still decides.
        attempt = apply_confirmation(db, order, channel="whatsapp", outcome="no_answer",
                                     update_status=False, now=_alg(2026, 11, 28, 10))
        assert order.status == OrderStatus.PENDING and order.queue_state == "scheduled"
        assert order.attempt_count == 0 and attempt.reason_code is None
        assert _utc(order.callback_at) == _alg(2026, 11, 27, 10).astimezone(timezone.utc)
    finally:
        db.rollback()
        db.close()


def test_whatsapp_result_keeps_another_actors_live_claim():
    from decimal import Decimal
    db = SessionLocal()
    try:
        now = _alg(2026, 11, 26, 10)
        for outcome, update_status in (("no_answer", False), ("needs_review", False), ("cancelled", False)):
            order = _order(db)
            order.claimed_by, order.claimed_by_name = "member-a", "Sara"
            order.claimed_until = now + timedelta(minutes=5)
            order.pending_upsell = Decimal("500")
            attempt = apply_confirmation(db, order, channel="whatsapp", outcome=outcome,
                                         update_status=update_status, now=now)
            assert order.claimed_by == "member-a" and order.claimed_by_name == "Sara", outcome
            assert order.pending_upsell == Decimal("500") and attempt.upsell_amount is None, outcome
            assert order.status == OrderStatus.PENDING, outcome
        # The queue effect itself still applies to a no-reply.
        order = _order(db)
        order.claimed_by, order.claimed_until = "member-a", now + timedelta(minutes=5)
        apply_confirmation(db, order, channel="whatsapp", outcome="no_answer", update_status=False, now=now)
        assert order.attempt_count == 1 and order.queue_state == "scheduled" and order.claimed_by == "member-a"
        # An expired claim is cleared as before.
        stale = _order(db)
        stale.claimed_by, stale.claimed_until = "member-a", now - timedelta(minutes=1)
        apply_confirmation(db, stale, channel="whatsapp", outcome="no_answer", update_status=False, now=now)
        assert stale.claimed_by is None
        # The customer's closing answer closes the queue and frees the claim.
        closing = _order(db)
        closing.claimed_by, closing.claimed_until = "member-a", now + timedelta(minutes=5)
        apply_confirmation(db, closing, channel="whatsapp", outcome="confirmed", now=now)
        assert closing.status == OrderStatus.CONFIRMED and closing.queue_state == "closed"
        assert closing.claimed_by is None
    finally:
        db.rollback()
        db.close()


def test_drawer_whatsapp_channel_no_answer_after_callback_still_counts():
    """The deployed drawer defaults to channel=whatsapp: a person's no_answer there
    follows the manual rules even after a manual callback."""
    from uuid import UUID
    db = SessionLocal()
    try:
        order_id, headers = _api_order(db)
        callback_at = (datetime.now(timezone.utc) + timedelta(days=2)).isoformat()
        assert _post(order_id, headers, outcome="callback", callback_at=callback_at).status_code == 201
        response = client.post(f"/api/v1/orders/{order_id}/confirmation-attempts",
                               json={"channel": "whatsapp", "outcome": "no_answer"}, headers=headers)
        assert response.status_code == 201, response.text
        db.expire_all()
        order = db.get(Order, UUID(order_id))
        assert order.attempt_count == 1 and order.queue_state == "scheduled"
        assert _utc(order.callback_at) < datetime.fromisoformat(callback_at)  # rescheduled to the retry
    finally:
        db.rollback()
        db.close()


def test_whatsapp_auto_cancel_releases_claim_and_upsell():
    from decimal import Decimal
    db = SessionLocal()
    try:
        order = _order(db, confirmation_on_max="cancel", confirmation_max_attempts=1)
        now = _alg(2026, 11, 26, 10)
        order.claimed_by, order.claimed_by_name = "member-a", "Sara"
        order.claimed_until = now + timedelta(minutes=5)
        order.pending_upsell = Decimal("500")
        attempt = apply_confirmation(db, order, channel="whatsapp", outcome="no_answer",
                                     update_status=False, now=now)
        assert order.status == OrderStatus.CANCELLED and order.queue_state == "closed"
        assert attempt.reason_code == "unreachable"
        assert order.claimed_by is None and order.claimed_until is None and order.claimed_by_name is None
        assert order.pending_upsell is None and attempt.upsell_amount is None
    finally:
        db.rollback()
        db.close()
