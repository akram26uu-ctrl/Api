"""Regression tests for the rules-v9 risk-engine fixes.

- a new name on a phone with a bad history does not start clean
- a signal with weight 0 is off: not reported, not feeding combined signals
- NEW_DEVICE needs a known previous device
- neutral outcomes (stock, Ordium's own decision) do not dilute global reputation
- global IP reputation ignores history older than the window
"""
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from app.core.risk_config import GLOBAL_IP_WINDOW_DAYS
from app.db.database import SessionLocal
from app.models.customer import Customer
from app.models.device_identifier import DeviceIdentifier
from app.models.enums import MerchantStatus, OrderStatus, RiskEventType
from app.models.merchant import Merchant
from app.models.order import Order
from app.models.order_outcome import OrderOutcome
from app.models.phone_identifier import PhoneIdentifier
from app.services.risk_service import RiskService


def _merchant(db, age_days: int = 60):
    m = Merchant(
        name="V9", email=f"v9-{uuid4()}@ordium.local", status=MerchantStatus.ACTIVE,
        created_at=datetime.now(timezone.utc) - timedelta(days=age_days),
    )
    db.add(m)
    db.flush()
    return m


def _customer(db, label="c"):
    c = Customer(first_name=label, last_name="User", normalized_name=f"{label} {uuid4().hex}")
    db.add(c)
    db.flush()
    return c


def _phone(db):
    p = PhoneIdentifier(phone=f"066{uuid4().int % 10**7:07d}")
    db.add(p)
    db.flush()
    return p


def _device(db):
    d = DeviceIdentifier(fingerprint=f"v9-{uuid4().hex}")
    db.add(d)
    db.flush()
    return d


def _order(db, merchant, customer=None, **kw):
    base = dict(
        merchant_id=merchant.id, customer_id=customer.id if customer else None,
        external_order_id=f"V9-{uuid4()}", status=OrderStatus.PENDING, total_amount=5000,
        currency="DZD", first_name="V", last_name="Nine", environment="live", data_origin="real",
        created_at=datetime.now(timezone.utc) - timedelta(days=3),
    )
    base.update(kw)
    order = Order(**base)
    db.add(order)
    db.flush()
    return order


def _assess(db, order):
    result = RiskService(db).assess_order(order)
    return {e.event_type: e for e in result.events}, result


def _session():
    return SessionLocal()


def test_new_name_on_a_phone_with_bad_history_is_flagged():
    db = _session()
    try:
        m, phone = _merchant(db), _phone(db)
        refuser = _customer(db, "refuser")
        for _ in range(5):
            _order(db, m, refuser, phone_identifier_id=phone.id, status=OrderStatus.RETURNED)
        current = _order(db, m, _customer(db, "new name"), phone_identifier_id=phone.id,
                         created_at=datetime.now(timezone.utc))
        events, _ = _assess(db, current)
        event = events[RiskEventType.HIGH_CANCEL_RATE]
        assert event.event_data["cancelled_orders"] == 5
        assert event.event_data["history_scope"] == "phone"
    finally:
        db.rollback()
        db.close()


def test_good_phone_history_does_not_flag_a_new_name():
    db = _session()
    try:
        m, phone = _merchant(db), _phone(db)
        buyer = _customer(db, "buyer")
        for _ in range(5):
            _order(db, m, buyer, phone_identifier_id=phone.id, status=OrderStatus.DELIVERED)
        current = _order(db, m, _customer(db, "relative"), phone_identifier_id=phone.id,
                         created_at=datetime.now(timezone.utc))
        events, _ = _assess(db, current)
        assert RiskEventType.HIGH_CANCEL_RATE not in events
    finally:
        db.rollback()
        db.close()


def test_proven_buyer_is_not_blamed_for_others_on_a_shared_phone():
    db = _session()
    try:
        m, phone = _merchant(db), _phone(db)
        sibling, buyer = _customer(db, "sibling"), _customer(db, "buyer")
        for _ in range(7):
            _order(db, m, sibling, phone_identifier_id=phone.id, status=OrderStatus.RETURNED)
        for _ in range(3):
            _order(db, m, buyer, phone_identifier_id=phone.id, status=OrderStatus.DELIVERED)
        current = _order(db, m, buyer, phone_identifier_id=phone.id, created_at=datetime.now(timezone.utc))
        events, _ = _assess(db, current)
        assert RiskEventType.TRUSTED_CUSTOMER_HISTORY in events
        assert RiskEventType.HIGH_CANCEL_RATE not in events
    finally:
        db.rollback()
        db.close()


def test_phone_only_history_does_not_trigger_the_strong_combination():
    db = _session()
    try:
        m, phone, device = _merchant(db), _phone(db), _device(db)
        other = _customer(db, "other")
        for _ in range(10):
            _order(db, m, other, phone_identifier_id=phone.id, device_identifier_id=device.id,
                   status=OrderStatus.RETURNED)
        current = _order(db, m, _customer(db, "new name"), phone_identifier_id=phone.id,
                         device_identifier_id=device.id, created_at=datetime.now(timezone.utc))
        events, _ = _assess(db, current)
        assert events[RiskEventType.HIGH_CANCEL_RATE].event_data["history_scope"] == "phone"
        assert {RiskEventType.PHONE_REUSED, RiskEventType.DEVICE_REUSED} <= set(events)
        assert RiskEventType.STRONG_IDENTITY_COMBINATION not in events
    finally:
        db.rollback()
        db.close()


def _combination_case(db, phone_reuse_score: int | None):
    m, phone, device = _merchant(db), _phone(db), _device(db)
    customer = _customer(db, "combo")
    for _ in range(10):
        _order(db, m, customer, phone_identifier_id=phone.id, device_identifier_id=device.id,
               status=OrderStatus.RETURNED)
    current = _order(db, m, customer, phone_identifier_id=phone.id, device_identifier_id=device.id,
                     created_at=datetime.now(timezone.utc))
    service = RiskService(db)
    if phone_reuse_score is not None:
        service._get_or_create_profile(m.id).phone_reuse_score = phone_reuse_score
        db.flush()
    result = service.assess_order(current)
    return {e.event_type for e in result.events}, result


def test_zero_weight_signal_is_off_and_does_not_feed_combinations():
    db = _session()
    try:
        enabled, _ = _combination_case(db, None)
        assert {RiskEventType.PHONE_REUSED, RiskEventType.STRONG_IDENTITY_COMBINATION} <= enabled

        disabled, result = _combination_case(db, 0)
        assert RiskEventType.PHONE_REUSED not in disabled
        assert RiskEventType.STRONG_IDENTITY_COMBINATION not in disabled
        assert RiskEventType.HIGH_CANCEL_RATE in disabled  # other signals untouched
        assert all(e.score_impact != 0 for e in result.events)
    finally:
        db.rollback()
        db.close()


def _new_device_events(db, previous_device: bool):
    m, phone = _merchant(db), _phone(db)
    customer = _customer(db, "device")
    old_device = _device(db) if previous_device else None
    for _ in range(3):
        # Not delivered yet: a proven buyer (trusted history) would suppress NEW_DEVICE.
        _order(db, m, customer, phone_identifier_id=phone.id,
               device_identifier_id=old_device.id if old_device else None)
    current = _order(db, m, customer, phone_identifier_id=phone.id, device_identifier_id=_device(db).id,
                     created_at=datetime.now(timezone.utc))
    return _assess(db, current)[0]


def test_new_device_needs_a_known_previous_device():
    db = _session()
    try:
        # History came without fingerprints (store integration): the first
        # fingerprint ever seen is not a "new" device.
        assert RiskEventType.NEW_DEVICE not in _new_device_events(db, previous_device=False)
        assert RiskEventType.NEW_DEVICE in _new_device_events(db, previous_device=True)
    finally:
        db.rollback()
        db.close()


def _global_case(db, *, column: str, neutral: int = 0, bad: int = 9, good: int = 3, days_ago: int = 2,
                 merchant_count: int = 3):
    """History for one identifier across merchants, then a fresh order on it."""
    now = datetime.now(timezone.utc)
    merchants = [_merchant(db) for _ in range(merchant_count)]
    phone = _phone(db)
    ip = f"41.{uuid4().int % 200 + 1}.{uuid4().int % 250}.{uuid4().int % 250}"
    key = {"phone_identifier_id": phone.id} if column == "phone" else {"ip_address": ip}
    plan = (
        [("cancelled", None, OrderStatus.CANCELLED)] * bad
        + [("delivered", None, OrderStatus.DELIVERED)] * good
        + [("cancelled", "out_of_stock", OrderStatus.CANCELLED)] * neutral
    )
    for i, (status, reason, order_status) in enumerate(plan):
        o = _order(db, merchants[i % merchant_count], _customer(db, f"g{i}"), status=order_status,
                   created_at=now - timedelta(days=days_ago, minutes=i), **key)
        db.add(OrderOutcome(order_id=o.id, outcome_status=status, reason=reason))
    db.flush()
    current = _order(db, merchants[0], _customer(db, "cur"), created_at=now, **key)
    return _assess(db, current)[0]


def test_neutral_outcomes_do_not_dilute_global_reputation():
    db = _session()
    try:
        # 9 bad / 12 labelled = 75% >= 70%. Twelve stock cancellations used to
        # count in the denominator (9/24 = 37%) and hid the bad phone.
        assert RiskEventType.GLOBAL_PHONE_REPUTATION in _global_case(db, column="phone")
        assert RiskEventType.GLOBAL_PHONE_REPUTATION in _global_case(db, column="phone", neutral=12)
        # Neutral outcomes are not evidence either: they cannot reach the
        # minimum number of labelled orders on their own.
        assert RiskEventType.GLOBAL_PHONE_REPUTATION not in _global_case(
            db, column="phone", bad=6, good=0, neutral=12,
        )
    finally:
        db.rollback()
        db.close()


def test_global_ip_reputation_ignores_stale_history():
    db = _session()
    try:
        recent = _global_case(db, column="ip", bad=18, good=4)
        assert RiskEventType.GLOBAL_IP_REPUTATION in recent
        stale = _global_case(db, column="ip", bad=18, good=4, days_ago=GLOBAL_IP_WINDOW_DAYS + 5)
        assert RiskEventType.GLOBAL_IP_REPUTATION not in stale
    finally:
        db.rollback()
        db.close()
