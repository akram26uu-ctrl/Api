"""Feature vector of an order *as it was when it arrived*.

Everything here is computed from data that existed at ``order.created_at``:
the order itself, the rules' verdict, and outcomes recorded before that
moment. The same function serves live orders and the backfill of old ones,
so training never sees information from the future.
"""
from __future__ import annotations

from datetime import timezone
from decimal import Decimal

from app.core.algeria_geo import resolve_wilaya, verify_location
from app.core.business_context import normalize_category
from app.models.enums import RiskEventType
from app.models.order import Order
from app.repositories.order_repository import OrderRepository

FEATURE_SCHEMA_VERSION = "ml-features-v1"

# Categorical features: kept as strings here, encoded by the trained model's
# own vocabulary (unknown values become "missing").
CATEGORICAL_FEATURES = ("wilaya_code", "store_category", "product_category", "source", "delivery_type")

_ADDRESS_LEVEL = {"none": 0, "partial": 1, "full": 2}
_COMMUNE_MATCH = {"missing": 0, "unknown": 1, "other_wilaya": 2, "contained": 3, "approximate": 4, "exact": 5}

SIGNAL_FEATURES = tuple(f"signal_{t.value}" for t in RiskEventType)

NUMERIC_FEATURES = (
    "amount", "item_count", "total_quantity", "distinct_categories", "max_unit_price",
    "hour", "weekday", "identity_confidence", "has_device", "has_ip",
    "address_level", "commune_match",
    "buyer_previous_orders", "buyer_previous_orders_30d", "buyer_delivered", "buyer_bad", "buyer_bad_rate",
    "phone_no_answer", "phone_confirmed", "phone_cancelled",
    "merchant_orders_90d", "merchant_bad_rate_90d",
    "rules_score", "rules_signal_count",
) + SIGNAL_FEATURES


def _utc(value):
    if value is None:
        return None
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def _float(value) -> float | None:
    if value is None:
        return None
    return float(value) if not isinstance(value, Decimal) else float(value)


def build_features(
    order: Order,
    *,
    signals: dict[str, int],
    rules_score: int,
    repository: OrderRepository,
    overrides: dict | None = None,
) -> dict:
    """Flat dict of numbers and strings. ``signals`` maps event type -> impact
    of the rule events that fired at creation (None: not known, backfill of a
    re-scored order). ``overrides`` replaces values that are mutable today but
    were recorded at creation (backfill reads them from the stored snapshot)."""
    # Query with the stored value as is (SQLite keeps naive timestamps);
    # read hour/weekday from its UTC form.
    as_of = order.created_at
    moment = _utc(as_of)
    items = list(order.items or [])
    categories = sorted({i.product_category_normalized for i in items if i.product_category_normalized})
    merchant = order.merchant
    address = order.address_identifier

    location = verify_location(address.wilaya, address.commune) if address is not None else None
    buyer = repository.history_as_of(order.merchant_id, order.environment, as_of, order.customer_id,
                                     order.phone_identifier_id, exclude_order_id=order.id)
    confirmations = repository.confirmation_history_as_of(order.merchant_id, order.environment, as_of,
                                                          order.phone_identifier_id, exclude_order_id=order.id)
    # Merchant volume/refusal rate moves slowly: read it at the start of the
    # hour, so live and backfilled rows agree and one query serves the hour.
    shop = _merchant_history(repository, order.merchant_id, order.environment, as_of.replace(minute=0, second=0, microsecond=0))
    labelled = buyer["delivered"] + buyer["bad"]

    features: dict = {
        "amount": _float(order.total_amount),
        "item_count": len(items),
        "total_quantity": sum(int(i.quantity) for i in items),
        "distinct_categories": len(categories),
        "max_unit_price": max((_float(i.unit_price) for i in items), default=None),
        "hour": moment.hour,
        "weekday": moment.weekday(),
        "identity_confidence": order.identity_confidence,
        "has_device": int(order.device_identifier_id is not None),
        "has_ip": int(bool(order.ip_address)),
        "address_level": _ADDRESS_LEVEL[location["level"]] if location else None,
        "commune_match": _COMMUNE_MATCH.get(location["commune_match"]) if location else None,
        "buyer_previous_orders": buyer["previous_orders"],
        "buyer_previous_orders_30d": buyer["previous_orders_30d"],
        "buyer_delivered": buyer["delivered"],
        "buyer_bad": buyer["bad"],
        "buyer_bad_rate": (buyer["bad"] / labelled) if labelled else None,
        "phone_no_answer": confirmations["no_answer"],
        "phone_confirmed": confirmations["confirmed"],
        "phone_cancelled": confirmations["cancelled"],
        "merchant_orders_90d": shop["orders"],
        "merchant_bad_rate_90d": shop["bad_rate"],
        "rules_score": int(rules_score),
        "rules_signal_count": sum(1 for v in signals.values() if v) if signals is not None else None,
        # categorical
        "wilaya_code": (location or {}).get("wilaya_code") or (resolve_wilaya(address.wilaya) if address else None),
        # The store's own main product type when set, else the merchant's activity.
        "store_category": (
            (order.store.product_categories or [None])[0] if order.store is not None and order.store.product_categories
            else (normalize_category(merchant.primary_business_category) if merchant else None)
        ),
        "product_category": categories[0] if len(categories) == 1 else ("mixed" if categories else None),
        "source": order.source or None,
        "delivery_type": order.delivery_type or None,
    }
    for name in SIGNAL_FEATURES:
        features[name] = int(signals.get(name.removeprefix("signal_"), 0)) if signals is not None else None
    if overrides:
        features.update({k: v for k, v in overrides.items() if k in features or k.startswith("_")})
    return features


_MERCHANT_CACHE: dict = {}
_MERCHANT_CACHE_MAX = 2000


def _merchant_history(repository: OrderRepository, merchant_id, environment: str, hour) -> dict:
    key = (merchant_id, environment, hour)
    cached = _MERCHANT_CACHE.get(key)
    if cached is None:
        cached = repository.merchant_history_as_of(merchant_id, environment, hour)
        if len(_MERCHANT_CACHE) >= _MERCHANT_CACHE_MAX:
            _MERCHANT_CACHE.clear()
        _MERCHANT_CACHE[key] = cached
    return cached


def signals_from_events(events) -> dict[str, int]:
    """Event type -> summed impact (several events of one type are summed)."""
    out: dict[str, int] = {}
    for event in events:
        key = event.event_type.value if hasattr(event.event_type, "value") else str(event.event_type)
        out[key] = out.get(key, 0) + int(event.score_impact)
    return out
