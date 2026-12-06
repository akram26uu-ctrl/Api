"""Compact, token-lean description of an order for the reviewer model."""
from datetime import datetime, timedelta, timezone
import re

from sqlalchemy import or_, select
from sqlalchemy.orm import Session, selectinload

from app.core.algeria_geo import verify_location
from app.core.business_context import normalize_category
from app.models.order import Order
from app.models.risk_assessment import RiskAssessment
from app.models.risk_event import RiskEvent
from app.models.risk_model import RiskModelFeatures
from app.repositories.order_repository import OrderRepository

MAX_ITEMS = 8
MAX_LAST_ORDERS = 5
MAX_EVENT_KEYS = 4


# Event data keys that describe the rule, not the order: the model gets the
# evidence (counts, rates, issues) and not the rule's own settings.
_RULE_SETTING_KEYS = re.compile(r"^(threshold|minimum|min_|window|customer_threshold|phone_threshold|spike_multiplier|scope|signal_strength|evidence|provider)")

# Algeria is UTC+1 all year.
_DZ_OFFSET_HOURS = 1


def build_context(db: Session, order: Order, assessment: RiskAssessment, *, send_pii: bool) -> dict:
    buyer = _buyer(db, order, send_pii)
    snapshot = assessment.feature_snapshot.features if assessment.feature_snapshot is not None else {}
    context = _strip({
        "o": _order(db, order, send_pii),
        "s": _store(db, order),
        "b": buyer,
        "r": {
            "score": assessment.score,
            # The engine's own decision, before the merchant's shadow mode downgrades it.
            "dec": (snapshot or {}).get("engine_decision") or assessment.decision.value,
            # The merchant's review / reject thresholds, so the model's score means the same thing.
            "thr": _thresholds(db, order),
            "sig": [_signal(event) for event in assessment.events
                    if event.score_impact and event.event_type.value != "ai_review"],
        },
        "ml": _ml_probability(db, order),
    })
    # Zeros carry meaning here: a clean score, and a buyer with no history.
    context["r"]["score"] = assessment.score
    context["b"]["prev"] = buyer["prev"]
    return context


def _strip(value):
    """Drop None, empty and zero values, recursively."""
    if isinstance(value, dict):
        value = {key: _strip(item) for key, item in value.items()}
        return {key: item for key, item in value.items() if not _is_empty(item)}
    if isinstance(value, list):
        return [item for item in (_strip(item) for item in value) if not _is_empty(item)]
    return value


def _is_empty(value) -> bool:
    return value is None or value == "" or value == 0 or value == [] or value == {}


def _order(db: Session, order: Order, send_pii: bool) -> dict:
    address = order.address_identifier
    local = _utc(order.created_at) + timedelta(hours=_DZ_OFFSET_HOURS)
    return {
        "amt": int(order.total_amount),
        "items": [
            {
                "n": item.product_name[:40],
                "c": item.product_category_normalized,
                "q": item.quantity,
                "p": int(item.unit_price),
            }
            for item in order.items[:MAX_ITEMS]
        ],
        "wil": address.wilaya if address else None,
        "com": address.commune if address else None,
        # The street line often holds names, "chez X" or phone numbers: only
        # with PII allowed. Otherwise its shape is enough to judge it.
        "addr": _street(order, address) if send_pii else None,
        "addr_len": len(_street(order, address) or "") if not send_pii else None,
        "dlv": order.delivery_type,
        "src": order.source,
        "hr": local.hour,
        "st": order.status.value if order.status.value != "pending" else None,
        "confirm": _last_confirmation(db, order),
        "addr_check": verify_location(address.wilaya, address.commune)["level"] if address else "none",
    }


def _last_confirmation(db: Session, order: Order) -> str | None:
    """Latest confirmation answer for this order (call or WhatsApp), if any."""
    from app.models.order_confirmation_attempt import OrderConfirmationAttempt
    return db.scalar(
        select(OrderConfirmationAttempt.outcome)
        .where(OrderConfirmationAttempt.order_id == order.id)
        .order_by(OrderConfirmationAttempt.created_at.desc())
        .limit(1)
    )


def _street(order, address) -> str | None:
    typed = " ".join((getattr(order, "address_text", None) or "").split())[:80]
    if typed:
        return typed  # the customer's own text when the order has it
    if address is None:
        return None
    # normalized_address is "<street>,<commune>,<wilaya>" (OrderService._normalize_address);
    # commune and wilaya are sent separately, so keep only the street.
    street = (address.normalized_address or "").rsplit(",", 2)[0]
    return " ".join(street.replace(",", " ").split())[:80] or None


def _thresholds(db: Session, order: Order) -> list[int] | None:
    from app.repositories.risk_profile_repository import RiskProfileRepository
    profile = RiskProfileRepository(db).get_by_merchant_id(order.merchant_id)
    return [int(profile.review_threshold), int(profile.reject_threshold)] if profile is not None else None


def _store(db: Session, order: Order) -> dict:
    categories = order.store.product_categories if order.store else None
    category = categories[0] if categories else normalize_category(order.merchant.primary_business_category)
    merchant = OrderRepository(db).merchant_history_as_of(order.merchant_id, order.environment, order.created_at)
    bad_rate = merchant["bad_rate"]
    return {
        "cat": category,
        "bad90": round(bad_rate, 2) if bad_rate is not None else None,
        "n90": merchant["orders"],
    }


def _buyer(db: Session, order: Order, send_pii: bool) -> dict:
    repository = OrderRepository(db)
    history = repository.history_as_of(
        order.merchant_id, order.environment, order.created_at,
        order.customer_id, order.phone_identifier_id, exclude_order_id=order.id,
    )
    confirmations = repository.confirmation_history_as_of(
        order.merchant_id, order.environment, order.created_at,
        order.phone_identifier_id, exclude_order_id=order.id,
    )
    phone = order.phone_identifier.phone if order.phone_identifier else None
    return {
        "name": f"{order.first_name} {order.last_name}".strip() if send_pii else None,
        "ph": phone if send_pii or not phone else _mask_phone(phone),
        "conf": order.identity_confidence,
        "prev": history["previous_orders"],
        "deliv": history["delivered"],
        "bad": history["bad"],
        "no_ans": confirmations["no_answer"],
        "conf_ok": confirmations["confirmed"],
        "last": _last_orders(db, order),
    }


def _mask_phone(phone: str) -> str:
    return f"{phone[:2]}******{phone[-2:]}"


def _last_orders(db: Session, order: Order) -> list[dict]:
    identities = [
        column == value
        for column, value in ((Order.customer_id, order.customer_id), (Order.phone_identifier_id, order.phone_identifier_id))
        if value is not None
    ]
    if not identities:
        return []
    previous = db.scalars(
        select(Order)
        .options(selectinload(Order.items))
        .where(
            Order.merchant_id == order.merchant_id,
            Order.environment == order.environment,
            Order.created_at < order.created_at,
            Order.id != order.id,
            or_(*identities),
        )
        .order_by(Order.created_at.desc())
        .limit(MAX_LAST_ORDERS)
    ).all()
    return [
        {
            "d": (_utc(order.created_at) - _utc(item.created_at)).days,
            "amt": int(item.total_amount),
            "st": item.status.value,
            "c": item.items[0].product_category_normalized if item.items else None,
        }
        for item in previous
    ]


def _signal(event: RiskEvent) -> dict:
    scalars = {
        key: value[:40] if isinstance(value, str) else value
        for key, value in (event.event_data or {}).items()
        if isinstance(value, (str, int, float, bool)) and not _RULE_SETTING_KEYS.match(key)
    }
    issues = (event.event_data or {}).get("issues")
    if isinstance(issues, list) and issues:
        scalars = {"issues": ",".join(str(i) for i in issues[:4]), **scalars}
    return {"t": event.event_type.value, "w": event.score_impact, "d": dict(list(scalars.items())[:MAX_EVENT_KEYS])}


def _ml_probability(db: Session, order: Order) -> float | None:
    probability = db.scalar(select(RiskModelFeatures.ml_probability).where(RiskModelFeatures.order_id == order.id))
    return round(probability, 2) if probability is not None else None


def _utc(value: datetime) -> datetime:
    """SQLite returns naive timestamps, Postgres aware ones: compare in UTC."""
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)
