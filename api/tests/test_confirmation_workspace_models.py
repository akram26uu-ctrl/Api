from uuid import uuid4

from app.db.database import SessionLocal
from app.models.address_identifier import AddressIdentifier
from app.models.customer import Customer
from app.models.enums import (
    CancelReason,
    ConfirmationOutcome,
    MerchantStatus,
    OrderStatus,
    QueueState,
)
from app.models.merchant import Merchant
from app.models.order import Order
from app.models.order_confirmation_attempt import OrderConfirmationAttempt
from app.models.phone_identifier import PhoneIdentifier


def test_new_order_defaults_to_open_queue():
    db = SessionLocal()
    try:
        merchant = Merchant(name="Q", email=f"q-{uuid4()}@ordium.local", status=MerchantStatus.ACTIVE)
        customer = Customer(first_name="T", last_name="U", normalized_name="t u")
        phone = PhoneIdentifier(phone=f"0555{uuid4().int % 10**6:06d}")
        address = AddressIdentifier(normalized_address="1 a", wilaya="Algiers", commune="Algiers", address_hash=uuid4().hex * 2)
        db.add_all([merchant, customer, phone, address])
        db.flush()
        order = Order(
            merchant_id=merchant.id, customer_id=customer.id, phone_identifier_id=phone.id,
            address_identifier_id=address.id, external_order_id="Q-1", status=OrderStatus.PENDING,
            total_amount=5000, currency="DZD", first_name="T", last_name="U",
            environment="live", data_origin="real",
        )
        db.add(order)
        db.flush()
        db.refresh(order)
        assert order.queue_state == "open"
        assert order.attempt_count == 0
        assert order.edited_after_scoring is False
        assert order.callback_at is None and order.claimed_by is None and order.pending_upsell is None

        attempt = OrderConfirmationAttempt(
            order_id=order.id, merchant_id=merchant.id, environment="live",
            channel="manual_call", outcome="cancelled", reason_code="changed_mind",
            actor_id="owner", actor_name="Owner", handle_seconds=42,
        )
        db.add(attempt)
        db.flush()
        assert attempt.reason_code == "changed_mind" and attempt.upsell_amount is None
    finally:
        db.rollback()
        db.close()


def test_merchant_confirmation_defaults():
    db = SessionLocal()
    try:
        merchant = Merchant(name="D", email=f"d-{uuid4()}@ordium.local", status=MerchantStatus.ACTIVE)
        db.add(merchant)
        db.flush()
        db.refresh(merchant)
        assert merchant.confirmation_max_attempts == 4
        assert merchant.confirmation_retry_minutes == 120
        assert merchant.confirmation_call_start == "08:00"
        assert merchant.confirmation_call_end == "21:00"
        assert merchant.confirmation_on_max == "unreachable"
    finally:
        db.rollback()
        db.close()


def test_confirmation_enums():
    assert {e.value for e in ConfirmationOutcome} == {
        "confirmed", "cancelled", "no_answer", "callback", "wrong_number",
        "duplicate", "postponed", "needs_review",
    }
    assert {e.value for e in CancelReason} == {
        "changed_mind", "price_too_high", "delivery_fee", "delivery_too_slow",
        "ordered_elsewhere", "never_ordered", "out_of_coverage", "other", "unreachable",
    }
    assert {e.value for e in QueueState} == {"open", "scheduled", "unreachable", "closed"}
