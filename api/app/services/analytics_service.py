"""Store analytics: one authoritative definition per metric.

Every query is scoped by merchant, API environment (TEST/LIVE never mix) and,
when selected, store. Aggregation runs in the database; Python only merges a
bounded number of grouped rows (statuses, buckets, carriers, wilayas, top-N).

Definitions (also exposed to the dashboard through ``DEFINITIONS``):

* Order cohort: orders whose ``created_at`` falls in [start, end) of the
  reporting period, after the active filters. Status counts use each order's
  *current* status.
* Confirmation outcome: the latest ``confirmed``/``cancelled`` confirmation
  attempt of an order. Order status is never used to infer a confirmation.
* Shipment cohort: shipments created in the period. Delivered / returned are
  the only terminal delivery outcomes; pending and in-transit shipments are
  excluded from delivery-rate denominators.
* Customer: a normalised phone identity (``orders.phone_identifier_id``), so
  "0555…" and "+213555…" count once. History is the same merchant, environment
  and store scope as the report.
* Money is always grouped by currency. Single-currency figures (AOV, product
  value) use the primary currency of the cohort and say so.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from typing import Any, Iterable
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import Integer, and_, case, distinct, extract, func, literal, or_, select
from sqlalchemy.orm import Session

from app.core.algeria_geo import resolve_wilaya, wilaya_name
from app.models.address_identifier import AddressIdentifier
from app.models.carrier_account import CarrierAccount
from app.models.carrier_warehouse import CarrierWarehouse
from app.models.enums import OrderStatus, RiskDecision
from app.models.order import Order
from app.models.order_confirmation_attempt import OrderConfirmationAttempt
from app.models.order_item import OrderItem
from app.models.phone_identifier import PhoneIdentifier
from app.models.product import Product, StockLevel, StockMovement
from app.models.risk_assessment import RiskAssessment
from app.models.risk_event import RiskEvent
from app.models.risk_profile import RiskProfile
from app.models.shipment import Shipment
from app.models.shipping_settings import ShippingSettings
from app.models.store import Store
from app.services.inventory_service import SALES_WINDOW_DAYS, InventoryService

# Confirmation results that cancel the order (D3); all count on the cancelled side.
DECISIVE_CANCEL_OUTCOMES = ("cancelled", "wrong_number", "duplicate")

DEFAULT_TIMEZONE = "Africa/Algiers"
MAX_RANGE_DAYS = 366
GRANULARITIES = ("hour", "day", "week", "month")
PRESETS = ("today", "yesterday", "last_7_days", "last_30_days", "last_90_days", "this_month", "previous_month", "custom")
SECTIONS = ("overview", "orders", "confirmation", "shipping", "risk", "customers", "products", "inventory", "geography", "insights")

AWAITING_DISPATCH = ("pending_dispatch", "accepted")
IN_TRANSIT = ("picked_up", "in_transit", "out_for_delivery", "delivery_attempt_failed")
STALE_TRANSIT_DAYS = 7
STALE_CONFIRMATION_HOURS = 24
# Rates and insights below this many terminal outcomes are reported but flagged.
MIN_SAMPLE = 20
PRODUCT_RETURN_MIN_SAMPLE = 5
VALUE_BANDS = (0, 2000, 5000, 10000, 20000, 50000)  # DZD-oriented lower bounds

DEFINITIONS: dict[str, str] = {
    "total_orders": "Orders created in the period (after filters).",
    "new_orders": "Orders still pending with no confirmation attempt recorded.",
    "awaiting_confirmation": "Orders still pending that already have a confirmation attempt.",
    "total_value": "Sum of order totals of all created orders, per currency.",
    "delivered_value": "Sum of order totals of orders whose current status is delivered, per currency.",
    "aov": "Total value / number of orders, primary currency only.",
    "delivered_aov": "Delivered value / delivered orders, primary currency only.",
    "order_delivery_rate": "Delivered orders / (delivered + returned orders). Open orders are excluded.",
    "order_return_rate": "Returned orders / (delivered + returned orders).",
    "cancellation_rate": "Cancelled orders / all created orders.",
    "confirmation_rate": "Orders whose latest decisive attempt is 'confirmed' / orders with a decisive attempt (confirmed or cancelled).",
    "time_to_confirmation": "First 'confirmed' attempt time minus order creation time.",
    "shipment_delivery_rate": "Delivered shipments / (delivered + returned shipments).",
    "shipment_return_rate": "Returned shipments / (delivered + returned shipments).",
    "dispatch_to_delivery": "delivered_at minus dispatched_at, shipments with both timestamps.",
    "order_to_delivery": "delivered_at minus order creation, delivered shipments.",
    "confirmation_to_dispatch": "dispatched_at minus first 'confirmed' attempt, shipments with both.",
    "repeat_customer_rate": "Customers with 2+ orders in the period / customers with 1+ order in the period.",
    "new_customers": "Customers whose first order in this store scope falls in the period.",
    "risk_levels": "Latest risk score against the merchant's review/reject thresholds.",
    "product_value": "Sum of quantity x unit price of order lines, primary currency only.",
    "available_stock": "On hand minus reserved, merchant location plus this environment's carrier warehouses.",
    "days_of_stock": f"Available units / average daily units shipped or delivered over the last {SALES_WINDOW_DAYS} days.",
}

UNAVAILABLE: dict[str, str] = {
    "shipping_costs": "No carrier fee or shipping cost is stored on shipments.",
    "delayed_shipments": "Carriers do not provide an expected delivery date; only shipments in transit for more than 7 days are reported.",
    "fraud_outcomes": "No verified fraud labels exist; risk decisions are not fraud verdicts and no false-positive rate is computed.",
    "acquisition_channel": "Only the order 'source' (integration/API) is recorded; marketing channels are not tracked.",
}


class AnalyticsInputError(ValueError):
    pass


@dataclass(frozen=True)
class AnalyticsScope:
    merchant_id: UUID
    environment: str
    store_id: UUID | None
    start: datetime  # UTC, inclusive
    end: datetime  # UTC, exclusive
    tz: ZoneInfo
    granularity: str
    status: OrderStatus | None = None
    source: str | None = None
    risk_decision: str | None = None  # allow | review | reject | not_evaluated
    carrier_account_id: UUID | None = None
    product: str | None = None  # product key from the products section

    @property
    def has_order_filters(self) -> bool:
        return any(v is not None for v in (self.status, self.source, self.risk_decision, self.product, self.carrier_account_id))

    def previous(self) -> "AnalyticsScope":
        length = self.end - self.start
        return replace(self, start=self.start - length, end=self.start)


# ---------------------------------------------------------------- periods --

def resolve_period(preset: str, date_from: date | None, date_to: date | None, tz_name: str,
                   now: datetime | None = None) -> tuple[datetime, datetime, ZoneInfo]:
    """Return a UTC [start, end) range for a preset or an inclusive custom date range."""
    try:
        tz = ZoneInfo(tz_name)
    except Exception as exc:  # ZoneInfoNotFoundError / ValueError
        raise AnalyticsInputError("Invalid timezone") from exc
    if preset not in PRESETS:
        raise AnalyticsInputError("Invalid period preset")
    today = (now or datetime.now(timezone.utc)).astimezone(tz).date()
    if preset == "today":
        first, last = today, today
    elif preset == "yesterday":
        first = last = today - timedelta(days=1)
    elif preset in ("last_7_days", "last_30_days", "last_90_days"):
        days = int(preset.split("_")[1])
        first, last = today - timedelta(days=days - 1), today
    elif preset == "this_month":
        first, last = today.replace(day=1), today
    elif preset == "previous_month":
        last = today.replace(day=1) - timedelta(days=1)
        first = last.replace(day=1)
    else:
        if date_from is None or date_to is None:
            raise AnalyticsInputError("A custom period needs both from and to dates")
        first, last = date_from, date_to
    if last < first:
        raise AnalyticsInputError("The period end is before its start")
    if (last - first).days + 1 > MAX_RANGE_DAYS:
        raise AnalyticsInputError(f"The period cannot exceed {MAX_RANGE_DAYS} days")
    start = datetime.combine(first, time.min, tz).astimezone(timezone.utc)
    end = datetime.combine(last + timedelta(days=1), time.min, tz).astimezone(timezone.utc)
    return start, end, tz


def choose_granularity(requested: str | None, start: datetime, end: datetime) -> str:
    span = end - start
    if requested in GRANULARITIES:
        if requested == "hour" and span > timedelta(days=7):
            return "day"
        return requested
    if span <= timedelta(days=2):
        return "hour"
    if span <= timedelta(days=62):
        return "day"
    if span <= timedelta(days=186):
        return "week"
    return "month"


def bucket_keys(start: datetime, end: datetime, tz: ZoneInfo, granularity: str) -> list[str]:
    """Every bucket key in the period, in the format produced by ``_bucket``."""
    local = start.astimezone(tz)
    cursor = _floor(local.replace(tzinfo=None), granularity)
    stop = end.astimezone(tz).replace(tzinfo=None)
    keys: list[str] = []
    while cursor < stop and len(keys) < 2000:
        keys.append(cursor.strftime("%Y-%m-%dT%H:00"))
        cursor = _advance(cursor, granularity)
    return keys


def _floor(value: datetime, granularity: str) -> datetime:
    if granularity == "hour":
        return value.replace(minute=0, second=0, microsecond=0)
    day = value.replace(hour=0, minute=0, second=0, microsecond=0)
    if granularity == "week":
        return day - timedelta(days=day.weekday())
    if granularity == "month":
        return day.replace(day=1)
    return day


def _advance(value: datetime, granularity: str) -> datetime:
    if granularity == "hour":
        return value + timedelta(hours=1)
    if granularity == "day":
        return value + timedelta(days=1)
    if granularity == "week":
        return value + timedelta(days=7)
    return (value.replace(day=28) + timedelta(days=4)).replace(day=1)


# ---------------------------------------------------------------- helpers --

def rate(numerator: int | float, denominator: int | float, digits: int = 1) -> float | None:
    return round(numerator / denominator * 100, digits) if denominator else None


def change_pct(current: float | int | None, previous: float | int | None) -> float | None:
    if current is None or previous is None or previous == 0:
        return None
    return round((current - previous) / abs(previous) * 100, 1)


def change_pp(current: float | None, previous: float | None) -> float | None:
    if current is None or previous is None:
        return None
    return round(current - previous, 1)


def mask_phone(phone: str | None) -> str | None:
    if not phone:
        return None
    digits = phone.strip()
    if len(digits) <= 4:
        return "•" * len(digits)
    return digits[:2] + "•" * (len(digits) - 4) + digits[-2:]


def _money(amounts: dict[str, Decimal | float]) -> list[dict[str, Any]]:
    return [{"currency": cur, "amount": round(float(val), 2)} for cur, val in sorted(amounts.items(), key=lambda kv: -float(kv[1]))]


def _num(value: Any) -> float:
    return float(value or 0)


def _avg_seconds(total: Any, n: Any) -> float | None:
    return round(float(total) / int(n), 1) if n else None


class AnalyticsService:
    def __init__(self, db: Session, scope: AnalyticsScope, *, now: datetime | None = None):
        self.db = db
        self.scope = scope
        self.now = now or datetime.now(timezone.utc)
        self.dialect = db.get_bind().dialect.name
        self._cache: dict[str, Any] = {}

    # ---------------------------------------------------------- SQL bits --
    def _bucket(self, column, granularity: str | None = None):
        granularity = granularity or self.scope.granularity
        tz_name = self.scope.tz.key
        if self.dialect == "postgresql":
            local = func.timezone(tz_name, column)
            return func.to_char(func.date_trunc(granularity, local), 'YYYY-MM-DD"T"HH24:00')
        modifier = self._sqlite_offset()
        if granularity == "hour":
            return func.strftime("%Y-%m-%dT%H:00", column, modifier)
        if granularity == "week":
            return func.strftime("%Y-%m-%dT00:00", column, modifier, "-6 days", "weekday 1")
        if granularity == "month":
            return func.strftime("%Y-%m-01T00:00", column, modifier)
        return func.strftime("%Y-%m-%dT00:00", column, modifier)

    def _sqlite_offset(self) -> str:
        # SQLite (tests, local dev) has no timezone database: use the offset at the
        # period start. Production PostgreSQL converts each timestamp exactly.
        offset = self.scope.tz.utcoffset(self.scope.start.replace(tzinfo=None)) or timedelta(0)
        return f"{int(offset.total_seconds() // 60):+d} minutes"

    def _dow_hour(self, column):
        if self.dialect == "postgresql":
            local = func.timezone(self.scope.tz.key, column)
            return func.cast(extract("isodow", local), Integer()), func.cast(extract("hour", local), Integer())
        modifier = self._sqlite_offset()
        return func.cast(func.strftime("%w", column, modifier), Integer()), func.cast(func.strftime("%H", column, modifier), Integer())

    def _seconds(self, later, earlier):
        if self.dialect == "postgresql":
            return extract("epoch", later - earlier)
        return (func.julianday(later) - func.julianday(earlier)) * 86400.0

    @staticmethod
    def _latest_assessment(column):
        return (
            select(column)
            .where(RiskAssessment.order_id == Order.id)
            .order_by(RiskAssessment.created_at.desc(), RiskAssessment.id.desc())
            .limit(1)
            .correlate(Order)
            .scalar_subquery()
        )

    @staticmethod
    def product_key(sku_column, name_column):
        return func.lower(func.trim(func.coalesce(func.nullif(func.trim(sku_column), ""), name_column)))

    def _scope_conditions(self, model) -> list:
        conditions = [model.merchant_id == self.scope.merchant_id, model.environment == self.scope.environment]
        if self.scope.store_id is not None:
            conditions.append(model.store_id == self.scope.store_id)
        return conditions

    def _order_filter_conditions(self, scope: AnalyticsScope) -> list:
        conditions = []
        if scope.status is not None:
            conditions.append(Order.status == scope.status)
        if scope.source is not None:
            conditions.append(Order.source == scope.source)
        if scope.risk_decision is not None:
            decision = self._latest_assessment(RiskAssessment.decision)
            conditions.append(decision.is_(None) if scope.risk_decision == "not_evaluated"
                              else decision == RiskDecision(scope.risk_decision))
        if scope.product is not None:
            conditions.append(
                select(OrderItem.id).where(OrderItem.order_id == Order.id,
                                           self.product_key(OrderItem.sku, OrderItem.product_name) == scope.product)
                .correlate(Order).exists())
        if scope.carrier_account_id is not None:
            conditions.append(
                select(Shipment.id).where(Shipment.order_id == Order.id,
                                          Shipment.carrier_account_id == scope.carrier_account_id)
                .correlate(Order).exists())
        return conditions

    def cohort(self, scope: AnalyticsScope | None = None):
        """Order cohort of a period as a subquery, with every grouping column precomputed.

        Grouping expressions live inside the subquery so PostgreSQL never has to
        match bound parameters between SELECT and GROUP BY.
        """
        scope = scope or self.scope
        dow, hour = self._dow_hour(Order.created_at)
        return (
            select(
                Order.id.label("id"),
                Order.status.label("status"),
                Order.total_amount.label("amount"),
                Order.currency.label("currency"),
                Order.created_at.label("created_at"),
                Order.phone_identifier_id.label("phone_id"),
                Order.store_id.label("store_id"),
                Order.source.label("source"),
                Order.address_identifier_id.label("address_id"),
                self._latest_assessment(RiskAssessment.decision).label("decision"),
                self._latest_assessment(RiskAssessment.score).label("score"),
                self._latest_assessment(RiskAssessment.id).label("assessment_id"),
                self._bucket(Order.created_at).label("bucket"),
                dow.label("dow"),
                hour.label("hour"),
            )
            .where(*self._scope_conditions(Order), Order.created_at >= scope.start, Order.created_at < scope.end,
                   *self._order_filter_conditions(scope))
            .subquery()
        )

    def _first_seen(self):
        """First order time of each customer (phone identity) in this merchant/env/store scope."""
        return (
            select(Order.phone_identifier_id.label("phone_id"), func.min(Order.created_at).label("first_at"))
            .where(*self._scope_conditions(Order), Order.phone_identifier_id.is_not(None))
            .group_by(Order.phone_identifier_id)
            .subquery()
        )

    def _decisive_attempts(self):
        """Latest decisive result per order, as ``confirmed`` or ``cancelled``.
        wrong_number and duplicate cancel the order too (D3), so they count as
        cancelled; callback/callback_requested/postponed/no_answer stay undecided."""
        outcome = case(
            (OrderConfirmationAttempt.outcome.in_(DECISIVE_CANCEL_OUTCOMES), literal("cancelled")),
            else_=OrderConfirmationAttempt.outcome,
        )
        ranked = (
            select(
                OrderConfirmationAttempt.order_id.label("order_id"),
                outcome.label("outcome"),
                OrderConfirmationAttempt.channel.label("channel"),
                func.row_number().over(
                    partition_by=OrderConfirmationAttempt.order_id,
                    order_by=(OrderConfirmationAttempt.created_at.desc(), OrderConfirmationAttempt.id.desc()),
                ).label("rn"),
            )
            .where(OrderConfirmationAttempt.merchant_id == self.scope.merchant_id,
                   OrderConfirmationAttempt.environment == self.scope.environment,
                   OrderConfirmationAttempt.outcome.in_(("confirmed", *DECISIVE_CANCEL_OUTCOMES)))
            .subquery()
        )
        return select(ranked.c.order_id, ranked.c.outcome, ranked.c.channel).where(ranked.c.rn == 1).subquery()

    def _first_confirmed(self):
        return (
            select(OrderConfirmationAttempt.order_id.label("order_id"),
                   func.min(OrderConfirmationAttempt.created_at).label("confirmed_at"))
            .where(OrderConfirmationAttempt.merchant_id == self.scope.merchant_id,
                   OrderConfirmationAttempt.environment == self.scope.environment,
                   OrderConfirmationAttempt.outcome == "confirmed")
            .group_by(OrderConfirmationAttempt.order_id)
            .subquery()
        )

    def _attempt_activity(self):
        return (
            select(OrderConfirmationAttempt.order_id.label("order_id"), func.count().label("attempts"))
            .where(OrderConfirmationAttempt.merchant_id == self.scope.merchant_id,
                   OrderConfirmationAttempt.environment == self.scope.environment)
            .group_by(OrderConfirmationAttempt.order_id)
            .subquery()
        )

    def _shipment_cohort(self, scope: AnalyticsScope | None = None):
        scope = scope or self.scope
        status_class = case(
            (Shipment.status.in_(AWAITING_DISPATCH), "awaiting_dispatch"),
            (Shipment.status.in_(IN_TRANSIT), "in_transit"),
            else_=Shipment.status,
        )
        conditions = [*self._scope_conditions(Shipment), Shipment.created_at >= scope.start, Shipment.created_at < scope.end]
        if scope.carrier_account_id is not None:
            conditions.append(Shipment.carrier_account_id == scope.carrier_account_id)
        order_filters = self._order_filter_conditions(replace(scope, carrier_account_id=None))
        if order_filters:
            conditions.append(Shipment.order_id.in_(select(Order.id).where(*self._scope_conditions(Order), *order_filters)))
        return (
            select(
                Shipment.id.label("id"),
                Shipment.order_id.label("order_id"),
                Shipment.status.label("status"),
                status_class.label("status_class"),
                Shipment.carrier_account_id.label("carrier_account_id"),
                Shipment.fulfillment.label("fulfillment"),
                Shipment.hold_reason.label("hold_reason"),
                Shipment.dispatched_at.label("dispatched_at"),
                Shipment.delivered_at.label("delivered_at"),
                Shipment.created_at.label("created_at"),
                self._bucket(Shipment.created_at).label("bucket"),
                case((and_(Shipment.status == "delivered", Shipment.dispatched_at.is_not(None), Shipment.delivered_at.is_not(None)),
                      self._seconds(Shipment.delivered_at, Shipment.dispatched_at)), else_=None).label("transit_seconds"),
            )
            .where(*conditions)
            .subquery()
        )

    # ------------------------------------------------------------ report --
    def report(self, sections: Iterable[str]) -> dict[str, Any]:
        wanted = [s for s in SECTIONS if s in set(sections)]
        result: dict[str, Any] = {"meta": self.meta()}
        for section in wanted:
            result[section] = self._section(section)
        return result

    def _memo(self, key: str, fn):
        if key not in self._cache:
            self._cache[key] = fn()
        return self._cache[key]

    def meta(self) -> dict[str, Any]:
        s = self.scope
        previous = s.previous()
        store_name = None
        if s.store_id is not None:
            store_name = self.db.execute(select(Store.name).where(Store.id == s.store_id)).scalar()
        tz = s.tz
        return {
            "merchant_scope": "merchant",
            "environment": s.environment,
            "store_id": str(s.store_id) if s.store_id else None,
            "store_name": store_name,
            "all_stores": s.store_id is None,
            "timezone": tz.key,
            "granularity": s.granularity,
            "period": {"start": s.start.isoformat(), "end": s.end.isoformat(),
                       "start_local": s.start.astimezone(tz).date().isoformat(),
                       "end_local": (s.end.astimezone(tz) - timedelta(seconds=1)).date().isoformat()},
            "previous_period": {"start": previous.start.isoformat(), "end": previous.end.isoformat(),
                                "start_local": previous.start.astimezone(tz).date().isoformat(),
                                "end_local": (previous.end.astimezone(tz) - timedelta(seconds=1)).date().isoformat()},
            "filters": {"status": s.status.value if s.status else None, "source": s.source,
                        "risk_decision": s.risk_decision, "product": s.product,
                        "carrier_account_id": str(s.carrier_account_id) if s.carrier_account_id else None},
            "generated_at": self.now.isoformat(),
            "freshness": "live",  # computed on request, no cache
            "definitions": DEFINITIONS,
            "unavailable": UNAVAILABLE,
            "min_sample": MIN_SAMPLE,
        }

    # ---------------------------------------------------------- overview --
    def _order_totals(self, scope: AnalyticsScope) -> dict[str, Any]:
        c = self.cohort(scope)
        activity = self._attempt_activity()
        decisive = self._decisive_attempts()
        rows = self.db.execute(
            select(c.c.status, c.c.currency, (activity.c.order_id.is_not(None)).label("touched"),
                   decisive.c.outcome, func.count(), func.coalesce(func.sum(c.c.amount), 0))
            .select_from(c)
            .outerjoin(activity, activity.c.order_id == c.c.id)
            .outerjoin(decisive, decisive.c.order_id == c.c.id)
            .group_by(c.c.status, c.c.currency, activity.c.order_id.is_not(None), decisive.c.outcome)
        ).all()
        status_counts: dict[str, int] = defaultdict(int)
        value: dict[str, Decimal] = defaultdict(Decimal)
        delivered_value: dict[str, Decimal] = defaultdict(Decimal)
        currency_orders: dict[str, int] = defaultdict(int)
        currency_delivered: dict[str, int] = defaultdict(int)
        new_orders = awaiting = confirmed = rejected = 0
        for status, currency, touched, outcome, count, amount in rows:
            status_value = status.value if isinstance(status, OrderStatus) else str(status)
            status_counts[status_value] += count
            value[currency] += Decimal(amount)
            currency_orders[currency] += count
            if status_value == "delivered":
                delivered_value[currency] += Decimal(amount)
                currency_delivered[currency] += count
            if status_value == "pending":
                if touched:
                    awaiting += count
                else:
                    new_orders += count
            if outcome == "confirmed":
                confirmed += count
            elif outcome == "cancelled":
                rejected += count
        total = sum(status_counts.values())
        primary = max(currency_orders, key=lambda cur: currency_orders[cur]) if currency_orders else None
        delivered = status_counts.get("delivered", 0)
        returned = status_counts.get("returned", 0)
        terminal = delivered + returned
        return {
            "total_orders": total,
            "status_counts": {st.value: status_counts.get(st.value, 0) for st in OrderStatus},
            "new_orders": new_orders,
            "awaiting_confirmation": awaiting,
            "confirmed_orders": status_counts.get("confirmed", 0),
            "pending_orders": status_counts.get("pending", 0),
            "cancelled_orders": status_counts.get("cancelled", 0),
            "shipped_orders": status_counts.get("shipped", 0),
            "delivered_orders": delivered,
            "returned_orders": returned,
            "total_value": _money(value),
            "delivered_value": _money(delivered_value),
            "primary_currency": primary,
            "currencies": sorted(currency_orders),
            "mixed_currencies": len(currency_orders) > 1,
            "aov": round(float(value[primary]) / currency_orders[primary], 2) if primary else None,
            "delivered_aov": round(float(delivered_value[primary]) / currency_delivered[primary], 2)
            if primary and currency_delivered.get(primary) else None,
            "primary_value": round(float(value[primary]), 2) if primary else 0.0,
            "primary_delivered_value": round(float(delivered_value.get(primary, 0)), 2) if primary else 0.0,
            "delivery_success_rate": rate(delivered, terminal),
            "return_rate": rate(returned, terminal),
            "terminal_orders": terminal,
            "cancellation_rate": rate(status_counts.get("cancelled", 0), total),
            "confirmation_rate": rate(confirmed, confirmed + rejected),
            "confirmation_decided": confirmed + rejected,
            "confirmation_confirmed": confirmed,
            "confirmation_rejected": rejected,
        }

    def _order_series(self) -> list[dict[str, Any]]:
        c = self.cohort()
        totals = self._memo("order_totals", lambda: self._order_totals(self.scope))
        primary = totals["primary_currency"]
        primary_amount = case((c.c.currency == primary, c.c.amount), else_=0) if primary else literal(0)
        primary_count = case((c.c.currency == primary, 1), else_=0) if primary else literal(0)
        rows = self.db.execute(
            select(c.c.bucket, c.c.status, func.count(), func.coalesce(func.sum(primary_amount), 0), func.coalesce(func.sum(primary_count), 0))
            .group_by(c.c.bucket, c.c.status)
        ).all()
        points = {key: {"bucket": key, "orders": 0, "value": 0.0, "value_orders": 0, "delivered": 0, "returned": 0,
                        "cancelled": 0, "confirmed": 0, "pending": 0, "shipped": 0}
                  for key in bucket_keys(self.scope.start, self.scope.end, self.scope.tz, self.scope.granularity)}
        for bucket, status, count, amount, value_orders in rows:
            point = points.get(bucket)
            if point is None:
                continue
            status_value = status.value if isinstance(status, OrderStatus) else str(status)
            point["orders"] += count
            point["value"] += float(amount)
            point["value_orders"] += int(value_orders)
            if status_value in point:
                point[status_value] += count
        out = []
        for point in points.values():
            terminal = point["delivered"] + point["returned"]
            point["value"] = round(point["value"], 2)
            point["aov"] = round(point["value"] / point["value_orders"], 2) if point["value_orders"] else None
            point["delivery_success_rate"] = rate(point["delivered"], terminal)
            point["cancellation_rate"] = rate(point["cancelled"], point["orders"])
            out.append(point)
        return out

    def attention(self) -> dict[str, Any]:
        """Current snapshot (not period-bound) of work that needs a merchant decision."""
        stale_before = self.now - timedelta(hours=STALE_CONFIRMATION_HOURS)
        base = [*self._scope_conditions(Order)]
        stale = self.db.execute(select(func.count()).select_from(Order).where(
            *base, Order.status == OrderStatus.PENDING, Order.created_at < stale_before)).scalar() or 0
        review = self.db.execute(select(func.count()).select_from(Order).where(
            *base, Order.status == OrderStatus.PENDING,
            self._latest_assessment(RiskAssessment.decision).in_((RiskDecision.REVIEW, RiskDecision.REJECT)))).scalar() or 0
        ship_rows = self.db.execute(
            select(Shipment.status, Shipment.hold_reason.is_not(None), func.count())
            .where(*self._scope_conditions(Shipment), Shipment.status.in_(("dispatch_failed", "pending_dispatch")))
            .group_by(Shipment.status, Shipment.hold_reason.is_not(None))
        ).all()
        failed = sum(n for st, _, n in ship_rows if st == "dispatch_failed")
        held = sum(n for st, is_held, n in ship_rows if st == "pending_dispatch" and is_held)
        return {
            "stale_pending_confirmation": int(stale),
            "stale_threshold_hours": STALE_CONFIRMATION_HOURS,
            "pending_risk_review": int(review),
            "dispatch_failed": int(failed),
            "held_shipments": int(held),
            "total": int(stale + review + failed + held),
        }

    def overview(self) -> dict[str, Any]:
        current = self._memo("order_totals", lambda: self._order_totals(self.scope))
        previous = self._memo("order_totals_prev", lambda: self._order_totals(self.scope.previous()))
        count_keys = ("total_orders", "new_orders", "awaiting_confirmation", "confirmed_orders", "pending_orders",
                      "cancelled_orders", "shipped_orders", "delivered_orders", "returned_orders")
        value_keys = ("primary_value", "primary_delivered_value", "aov", "delivered_aov")
        rate_keys = ("delivery_success_rate", "return_rate", "cancellation_rate", "confirmation_rate")
        same_currency = previous["primary_currency"] in (None, current["primary_currency"])
        metrics: dict[str, Any] = {}
        for key in count_keys:
            metrics[key] = {"value": current[key], "previous": previous[key], "change_pct": change_pct(current[key], previous[key])}
        for key in value_keys:
            prev = previous[key] if same_currency else None
            metrics[key] = {"value": current[key], "previous": prev, "change_pct": change_pct(current[key], prev)}
        for key in rate_keys:
            metrics[key] = {"value": current[key], "previous": previous[key], "change_pp": change_pp(current[key], previous[key])}
        metrics["delivery_success_rate"]["sample"] = current["terminal_orders"]
        metrics["return_rate"]["sample"] = current["terminal_orders"]
        metrics["confirmation_rate"]["sample"] = current["confirmation_decided"]
        return {
            "metrics": metrics,
            "status_counts": current["status_counts"],
            "total_value": current["total_value"],
            "delivered_value": current["delivered_value"],
            "primary_currency": current["primary_currency"],
            "currencies": current["currencies"],
            "mixed_currencies": current["mixed_currencies"],
            "series": self._memo("order_series", self._order_series),
            "attention": self.attention(),
        }

    # ------------------------------------------------------------ orders --
    def orders(self) -> dict[str, Any]:
        c = self.cohort()
        totals = self._memo("order_totals", lambda: self._order_totals(self.scope))
        primary = totals["primary_currency"]
        decision_rows = self.db.execute(select(c.c.decision, func.count()).group_by(c.c.decision)).all()
        by_decision = {"allow": 0, "review": 0, "reject": 0, "not_evaluated": 0}
        for decision, count in decision_rows:
            by_decision[decision.value if decision is not None else "not_evaluated"] += count

        source_rows = self.db.execute(
            select(c.c.source, func.count(), func.sum(case((c.c.status == OrderStatus.DELIVERED, 1), else_=0)),
                   func.sum(case((c.c.status == OrderStatus.RETURNED, 1), else_=0)),
                   func.sum(case((c.c.status == OrderStatus.CANCELLED, 1), else_=0)))
            .group_by(c.c.source).order_by(func.count().desc())
        ).all()
        by_source = [{"source": src, "orders": n, "delivered": int(d or 0), "returned": int(r or 0), "cancelled": int(x or 0),
                      "delivery_success_rate": rate(int(d or 0), int(d or 0) + int(r or 0))}
                     for src, n, d, r, x in source_rows]

        by_store = []
        if self.scope.store_id is None:
            store_rows = self.db.execute(
                select(c.c.store_id, Store.name, func.count(), func.sum(case((c.c.status == OrderStatus.DELIVERED, 1), else_=0)),
                       func.sum(case((c.c.status == OrderStatus.RETURNED, 1), else_=0)))
                .select_from(c).outerjoin(Store, Store.id == c.c.store_id)
                .group_by(c.c.store_id, Store.name).order_by(func.count().desc())
            ).all()
            by_store = [{"store_id": str(sid) if sid else None, "name": name, "orders": n,
                         "delivery_success_rate": rate(int(d or 0), int(d or 0) + int(r or 0))}
                        for sid, name, n, d, r in store_rows]

        distribution = []
        if primary:
            band = case(*[(c.c.amount >= lower, idx) for idx, lower in reversed(list(enumerate(VALUE_BANDS)))], else_=0)
            banded = select(band.label("band")).where(c.c.currency == primary).subquery()
            band_rows = dict(self.db.execute(select(banded.c.band, func.count()).group_by(banded.c.band)).all())
            for idx, lower in enumerate(VALUE_BANDS):
                upper = VALUE_BANDS[idx + 1] if idx + 1 < len(VALUE_BANDS) else None
                distribution.append({"min": lower, "max": upper, "orders": int(band_rows.get(idx, 0))})

        heat_rows = self.db.execute(select(c.c.dow, c.c.hour, func.count()).group_by(c.c.dow, c.c.hour)).all()
        heatmap = [[0] * 24 for _ in range(7)]  # Monday..Sunday x hour
        for dow, hour, count in heat_rows:
            if dow is None or hour is None:
                continue
            iso = int(dow)
            if self.dialect != "postgresql":
                iso = 7 if iso == 0 else iso
            heatmap[iso - 1][int(hour)] += count
        weekday_totals = [sum(row) for row in heatmap]
        hour_totals = [sum(heatmap[d][h] for d in range(7)) for h in range(24)]

        first = self._first_seen()
        nr = self.db.execute(
            select(c.c.bucket, case((c.c.phone_id.is_(None), "unknown"), (c.c.created_at > first.c.first_at, "repeat"), else_="new").label("kind"), func.count())
            .select_from(c).outerjoin(first, first.c.phone_id == c.c.phone_id)
            .group_by(c.c.bucket, "kind")
        ).all()
        new_vs_repeat = {"new": 0, "repeat": 0, "unknown": 0}
        nr_series = {key: {"bucket": key, "new": 0, "repeat": 0} for key in bucket_keys(self.scope.start, self.scope.end, self.scope.tz, self.scope.granularity)}
        for bucket, kind, count in nr:
            new_vs_repeat[kind] += count
            if bucket in nr_series and kind in ("new", "repeat"):
                nr_series[bucket][kind] += count

        return {
            "series": self._memo("order_series", self._order_series),
            "by_status": totals["status_counts"],
            "by_decision": by_decision,
            "by_source": by_source,
            "by_store": by_store,
            "value_distribution": distribution,
            "value_distribution_currency": primary,
            "heatmap": heatmap,
            "weekday_totals": weekday_totals,
            "hour_totals": hour_totals,
            "peak_weekday": (weekday_totals.index(max(weekday_totals)) + 1) if any(weekday_totals) else None,
            "peak_hour": hour_totals.index(max(hour_totals)) if any(hour_totals) else None,
            "new_vs_repeat": new_vs_repeat,
            "new_vs_repeat_series": list(nr_series.values()),
            "funnel": self._funnel(totals),
            "lost": {"cancelled": totals["cancelled_orders"], "returned": totals["returned_orders"]},
        }

    @staticmethod
    def _funnel(t: dict[str, Any]) -> list[dict[str, Any]]:
        sc = t["status_counts"]
        reached_confirmed = sc["confirmed"] + sc["shipped"] + sc["delivered"] + sc["returned"]
        reached_shipped = sc["shipped"] + sc["delivered"] + sc["returned"]
        return [
            {"stage": "created", "orders": t["total_orders"]},
            {"stage": "confirmed_or_later", "orders": reached_confirmed},
            {"stage": "shipped_or_later", "orders": reached_shipped},
            {"stage": "delivered", "orders": sc["delivered"]},
        ]

    # ------------------------------------------------------ confirmation --
    def _confirmation_core(self, scope: AnalyticsScope) -> dict[str, Any]:
        c = self.cohort(scope)
        activity = self._attempt_activity()
        decisive = self._decisive_attempts()
        first = self._first_confirmed()
        rows = self.db.execute(
            select(c.c.bucket, (activity.c.order_id.is_not(None)).label("touched"), decisive.c.outcome,
                   c.c.status, func.count(),
                   func.coalesce(func.sum(activity.c.attempts), 0))
            .select_from(c).outerjoin(activity, activity.c.order_id == c.c.id).outerjoin(decisive, decisive.c.order_id == c.c.id)
            .group_by(c.c.bucket, activity.c.order_id.is_not(None), decisive.c.outcome, c.c.status)
        ).all()
        series = {key: {"bucket": key, "confirmed": 0, "rejected": 0, "unresolved": 0}
                  for key in bucket_keys(scope.start, scope.end, scope.tz, scope.granularity)}
        totals = {"orders": 0, "with_activity": 0, "confirmed": 0, "rejected": 0, "unresolved": 0, "untouched_pending": 0, "attempts": 0}
        for bucket, touched, outcome, status, count, attempts in rows:
            is_pending = status == OrderStatus.PENDING or status == "pending"
            totals["orders"] += count
            totals["attempts"] += int(attempts or 0)
            point = series.get(bucket)
            if touched:
                totals["with_activity"] += count
            if outcome == "confirmed":
                totals["confirmed"] += count
                if point: point["confirmed"] += count
            elif outcome == "cancelled":
                totals["rejected"] += count
                if point: point["rejected"] += count
            elif touched:
                totals["unresolved"] += count
                if point: point["unresolved"] += count
            elif is_pending:
                totals["untouched_pending"] += count
        timing = self.db.execute(
            select(func.count(), func.coalesce(func.sum(self._seconds(first.c.confirmed_at, c.c.created_at)), 0))
            .select_from(c).join(first, first.c.order_id == c.c.id).where(first.c.confirmed_at >= c.c.created_at)
        ).one()
        decided = totals["confirmed"] + totals["rejected"]
        for point in series.values():
            point["confirmation_rate"] = rate(point["confirmed"], point["confirmed"] + point["rejected"])
        return {
            **totals,
            "requiring_confirmation": totals["with_activity"] + totals["untouched_pending"],
            "decided": decided,
            "confirmation_rate": rate(totals["confirmed"], decided),
            "failure_rate": rate(totals["rejected"], decided),
            "avg_seconds_to_confirmation": _avg_seconds(timing[1], timing[0]),
            "timed_confirmations": int(timing[0]),
            "average_attempts_per_order": round(totals["attempts"] / totals["with_activity"], 2) if totals["with_activity"] else None,
            "series": list(series.values()),
        }

    def confirmation(self) -> dict[str, Any]:
        current = self._memo("confirmation", lambda: self._confirmation_core(self.scope))
        previous = self._memo("confirmation_prev", lambda: self._confirmation_core(self.scope.previous()))
        c = self.cohort()
        decisive = self._decisive_attempts()
        channel_rows = self.db.execute(
            select(decisive.c.channel, decisive.c.outcome, func.count())
            .select_from(c).join(decisive, decisive.c.order_id == c.c.id)
            .group_by(decisive.c.channel, decisive.c.outcome)
        ).all()
        channels: dict[str, dict[str, Any]] = {}
        for channel, outcome, count in channel_rows:
            entry = channels.setdefault(channel, {"channel": channel, "confirmed": 0, "rejected": 0})
            entry["confirmed" if outcome == "confirmed" else "rejected"] += count
        for entry in channels.values():
            entry["confirmation_rate"] = rate(entry["confirmed"], entry["confirmed"] + entry["rejected"])
        outcome_rows = self.db.execute(
            select(OrderConfirmationAttempt.outcome, func.count())
            .where(OrderConfirmationAttempt.order_id.in_(select(c.c.id)),
                   OrderConfirmationAttempt.merchant_id == self.scope.merchant_id)
            .group_by(OrderConfirmationAttempt.outcome)
        ).all()
        # Waiting too long: current snapshot of pending orders in scope, by age.
        ages = {"24_48h": 0, "48_72h": 0, "over_72h": 0}
        h = lambda n: self.now - timedelta(hours=n)  # noqa: E731
        age_bucket = case((Order.created_at < h(72), "over_72h"), (Order.created_at < h(48), "48_72h"), else_="24_48h")
        aged = select(age_bucket.label("age")).where(*self._scope_conditions(Order), Order.status == OrderStatus.PENDING,
                                                     Order.created_at < h(STALE_CONFIRMATION_HOURS)).subquery()
        for age, count in self.db.execute(select(aged.c.age, func.count()).group_by(aged.c.age)).all():
            ages[age] = count
        return {
            **{k: v for k, v in current.items() if k != "series"},
            "series": current["series"],
            "previous": {"confirmation_rate": previous["confirmation_rate"], "decided": previous["decided"],
                         "avg_seconds_to_confirmation": previous["avg_seconds_to_confirmation"]},
            "change": {"confirmation_rate_pp": change_pp(current["confirmation_rate"], previous["confirmation_rate"]),
                       "avg_seconds_to_confirmation_pct": change_pct(current["avg_seconds_to_confirmation"], previous["avg_seconds_to_confirmation"])},
            "by_channel": sorted(channels.values(), key=lambda e: -(e["confirmed"] + e["rejected"])),
            "attempt_outcomes": {outcome: count for outcome, count in outcome_rows},
            "waiting_too_long": {**ages, "total": sum(ages.values()), "threshold_hours": STALE_CONFIRMATION_HOURS},
        }

    # ---------------------------------------------------------- shipping --
    def _shipping_core(self, scope: AnalyticsScope) -> dict[str, Any]:
        s = self._shipment_cohort(scope)
        rows = self.db.execute(select(s.c.status_class, func.count()).group_by(s.c.status_class)).all()
        classes = defaultdict(int, {k: v for k, v in rows})
        delivered, returned = classes["delivered"], classes["returned"]
        terminal = delivered + returned
        transit = self.db.execute(select(func.count(s.c.transit_seconds), func.coalesce(func.sum(s.c.transit_seconds), 0))).one()
        return {
            "total": sum(classes.values()),
            "awaiting_dispatch": classes["awaiting_dispatch"],
            "in_transit": classes["in_transit"],
            "delivered": delivered,
            "returning": classes["returning"],
            "returned": returned,
            "cancelled": classes["cancelled"],
            "dispatch_failed": classes["dispatch_failed"],
            "terminal": terminal,
            "delivery_success_rate": rate(delivered, terminal),
            "return_rate": rate(returned, terminal),
            "avg_dispatch_to_delivery_seconds": _avg_seconds(transit[1], transit[0]),
            "timed_deliveries": int(transit[0]),
        }

    def shipping(self) -> dict[str, Any]:
        current = self._memo("shipping", lambda: self._shipping_core(self.scope))
        previous = self._memo("shipping_prev", lambda: self._shipping_core(self.scope.previous()))
        s = self._shipment_cohort()
        first = self._first_confirmed()
        order_to_delivery = self.db.execute(
            select(func.count(), func.coalesce(func.sum(self._seconds(s.c.delivered_at, Order.created_at)), 0))
            .select_from(s).join(Order, Order.id == s.c.order_id)
            .where(s.c.status == "delivered", s.c.delivered_at.is_not(None), s.c.delivered_at >= Order.created_at)
        ).one()
        confirm_to_dispatch = self.db.execute(
            select(func.count(), func.coalesce(func.sum(self._seconds(s.c.dispatched_at, first.c.confirmed_at)), 0))
            .select_from(s).join(first, first.c.order_id == s.c.order_id)
            .where(s.c.dispatched_at.is_not(None), s.c.dispatched_at >= first.c.confirmed_at)
        ).one()
        carrier_rows = self.db.execute(
            select(s.c.carrier_account_id, s.c.fulfillment, CarrierAccount.display_name, CarrierAccount.carrier_code, s.c.status_class,
                   func.count(), func.count(s.c.transit_seconds), func.coalesce(func.sum(s.c.transit_seconds), 0))
            .select_from(s).outerjoin(CarrierAccount, CarrierAccount.id == s.c.carrier_account_id)
            .group_by(s.c.carrier_account_id, s.c.fulfillment, CarrierAccount.display_name, CarrierAccount.carrier_code, s.c.status_class)
        ).all()
        carriers: dict[str, dict[str, Any]] = {}
        for account_id, fulfillment, name, code, status_class, count, timed, seconds in carrier_rows:
            key = str(account_id) if account_id else f"none:{fulfillment}"
            entry = carriers.setdefault(key, {"carrier_account_id": str(account_id) if account_id else None,
                                              "name": name, "carrier_code": code, "fulfillment": fulfillment,
                                              "shipments": 0, "delivered": 0, "returned": 0, "in_transit": 0,
                                              "awaiting_dispatch": 0, "other": 0, "_timed": 0, "_seconds": 0.0})
            entry["shipments"] += count
            bucket = status_class if status_class in ("delivered", "returned", "in_transit", "awaiting_dispatch") else "other"
            entry[bucket] += count
            entry["_timed"] += int(timed)
            entry["_seconds"] += float(seconds)
        carrier_list = []
        for entry in carriers.values():
            terminal = entry["delivered"] + entry["returned"]
            entry["terminal"] = terminal
            entry["delivery_success_rate"] = rate(entry["delivered"], terminal)
            entry["return_rate"] = rate(entry["returned"], terminal)
            entry["avg_dispatch_to_delivery_seconds"] = _avg_seconds(entry.pop("_seconds"), entry.pop("_timed"))
            entry["low_sample"] = terminal < MIN_SAMPLE
            carrier_list.append(entry)
        carrier_list.sort(key=lambda e: -e["shipments"])

        series_rows = self.db.execute(select(s.c.bucket, s.c.status_class, func.count()).group_by(s.c.bucket, s.c.status_class)).all()
        series = {key: {"bucket": key, "shipments": 0, "delivered": 0, "returned": 0}
                  for key in bucket_keys(self.scope.start, self.scope.end, self.scope.tz, self.scope.granularity)}
        for bucket, status_class, count in series_rows:
            point = series.get(bucket)
            if point is None:
                continue
            point["shipments"] += count
            if status_class in ("delivered", "returned"):
                point[status_class] += count
        for point in series.values():
            point["delivery_success_rate"] = rate(point["delivered"], point["delivered"] + point["returned"])

        stale = self.db.execute(select(func.count()).select_from(s).where(
            s.c.status.in_(IN_TRANSIT), s.c.dispatched_at.is_not(None),
            s.c.dispatched_at < self.now - timedelta(days=STALE_TRANSIT_DAYS))).scalar() or 0
        return {
            **current,
            "previous": {k: previous[k] for k in ("total", "delivery_success_rate", "return_rate", "avg_dispatch_to_delivery_seconds", "terminal")},
            "change": {"total_pct": change_pct(current["total"], previous["total"]),
                       "delivery_success_rate_pp": change_pp(current["delivery_success_rate"], previous["delivery_success_rate"]),
                       "return_rate_pp": change_pp(current["return_rate"], previous["return_rate"]),
                       "avg_dispatch_to_delivery_pct": change_pct(current["avg_dispatch_to_delivery_seconds"], previous["avg_dispatch_to_delivery_seconds"])},
            "avg_order_to_delivery_seconds": _avg_seconds(order_to_delivery[1], order_to_delivery[0]),
            "avg_confirmation_to_dispatch_seconds": _avg_seconds(confirm_to_dispatch[1], confirm_to_dispatch[0]),
            "timed_dispatches": int(confirm_to_dispatch[0]),
            "stale_in_transit": int(stale),
            "stale_transit_days": STALE_TRANSIT_DAYS,
            "carriers": carrier_list,
            "series": list(series.values()),
            "shipping_costs": None,
        }

    # -------------------------------------------------------------- risk --
    def _thresholds(self) -> tuple[int, int]:
        profile = self.db.execute(select(RiskProfile.review_threshold, RiskProfile.reject_threshold)
                                  .where(RiskProfile.merchant_id == self.scope.merchant_id)).first()
        return (int(profile[0]), int(profile[1])) if profile else (50, 80)

    def risk(self) -> dict[str, Any]:
        c = self.cohort()
        review_t, reject_t = self._thresholds()
        level = case((c.c.score >= reject_t, "high"), (c.c.score >= review_t, "medium"), else_="low")
        graded = select(c.c.decision, c.c.score, c.c.bucket, c.c.status, c.c.store_id, c.c.source,
                        level.label("level"), (c.c.score // 10).label("band")).where(c.c.decision.is_not(None)).subquery()
        summary = self.db.execute(select(func.count(), func.avg(graded.c.score))).one()
        evaluated = int(summary[0] or 0)
        levels = {"low": 0, "medium": 0, "high": 0}
        for lv, n in self.db.execute(select(graded.c.level, func.count()).group_by(graded.c.level)).all():
            levels[lv] = n
        decisions = {"allow": 0, "review": 0, "reject": 0}
        outcome_matrix: dict[str, dict[str, int]] = {d: {st.value: 0 for st in OrderStatus} for d in decisions}
        for decision, status, n in self.db.execute(select(graded.c.decision, graded.c.status, func.count()).group_by(graded.c.decision, graded.c.status)).all():
            decisions[decision.value] += n
            outcome_matrix[decision.value][status.value if isinstance(status, OrderStatus) else str(status)] += n
        distribution = [0] * 10
        for band, n in self.db.execute(select(graded.c.band, func.count()).group_by(graded.c.band)).all():
            distribution[min(9, max(0, int(band or 0)))] += n
        series = {key: {"bucket": key, "allow": 0, "review": 0, "reject": 0}
                  for key in bucket_keys(self.scope.start, self.scope.end, self.scope.tz, self.scope.granularity)}
        for bucket, decision, n in self.db.execute(select(graded.c.bucket, graded.c.decision, func.count()).group_by(graded.c.bucket, graded.c.decision)).all():
            if bucket in series:
                series[bucket][decision.value] += n

        flagged = c.c.decision.in_((RiskDecision.REVIEW, RiskDecision.REJECT))
        signal_rows = self.db.execute(
            select(RiskEvent.event_type, func.count(distinct(c.c.id)),
                   func.count(distinct(case((flagged, c.c.id), else_=None))),
                   func.coalesce(func.sum(RiskEvent.score_impact), 0))
            .select_from(c).join(RiskEvent, RiskEvent.risk_assessment_id == c.c.assessment_id)
            .where(RiskEvent.score_impact > 0)
            .group_by(RiskEvent.event_type)
        ).all()
        flagged_total = decisions["review"] + decisions["reject"]
        signals = []
        for event_type, orders, flagged_orders, impact in signal_rows:
            signals.append({"signal": event_type.value if hasattr(event_type, "value") else str(event_type),
                            "orders": int(orders), "share": rate(int(orders), evaluated),
                            "flagged_orders": int(flagged_orders), "flagged_share": rate(int(flagged_orders), flagged_total),
                            "avg_impact": round(float(impact) / int(orders), 1) if orders else None})
        signals.sort(key=lambda e: -e["orders"])
        top_flagged = sorted((e for e in signals if e["flagged_orders"]), key=lambda e: -e["flagged_orders"])[:8]

        def grouped(column, label):
            out: dict[str, dict[str, Any]] = {}
            for key, decision, n in self.db.execute(select(column, graded.c.decision, func.count()).group_by(column, graded.c.decision)).all():
                entry = out.setdefault(str(key) if key is not None else "unknown", {label: str(key) if key is not None else None, "allow": 0, "review": 0, "reject": 0})
                entry[decision.value] += n
            for entry in out.values():
                total = entry["allow"] + entry["review"] + entry["reject"]
                entry["evaluated"] = total
                entry["flagged_rate"] = rate(entry["review"] + entry["reject"], total)
            return sorted(out.values(), key=lambda e: -e["evaluated"])

        by_store = grouped(graded.c.store_id, "store_id") if self.scope.store_id is None else []
        if by_store:
            names = dict(self.db.execute(select(Store.id, Store.name).where(Store.merchant_id == self.scope.merchant_id)).all())
            for entry in by_store:
                entry["name"] = names.get(UUID(entry["store_id"])) if entry["store_id"] else None
        return {
            "evaluated": evaluated,
            "avg_score": round(float(summary[1]), 1) if summary[1] is not None else None,
            "thresholds": {"review": review_t, "reject": reject_t},
            "levels": levels,
            "decisions": decisions,
            "decision_rates": {k: rate(v, evaluated) for k, v in decisions.items()},
            "score_distribution": [{"min": i * 10, "max": i * 10 + 9 if i < 9 else 100, "orders": n} for i, n in enumerate(distribution)],
            "series": list(series.values()),
            "signals": signals[:15],
            "top_flagged_signals": top_flagged,
            "by_store": by_store,
            "by_source": grouped(graded.c.source, "source"),
            "decision_outcomes": outcome_matrix,
            "disclaimer": "risk_decisions_are_not_fraud_verdicts",
        }

    # --------------------------------------------------------- customers --
    def customers(self) -> dict[str, Any]:
        c = self.cohort()
        first = self._first_seen()
        totals = self._memo("order_totals", lambda: self._order_totals(self.scope))
        primary = totals["primary_currency"]
        per_customer = (
            select(c.c.phone_id.label("phone_id"), func.count().label("orders"),
                   func.coalesce(func.sum(case((c.c.currency == primary, c.c.amount), else_=0)), 0).label("value"),
                   func.sum(case((c.c.status == OrderStatus.RETURNED, 1), else_=0)).label("returned"),
                   func.sum(case((c.c.status == OrderStatus.DELIVERED, 1), else_=0)).label("delivered"),
                   func.sum(case((c.c.status == OrderStatus.CANCELLED, 1), else_=0)).label("cancelled"))
            .where(c.c.phone_id.is_not(None)).group_by(c.c.phone_id).subquery()
        )
        agg = self.db.execute(select(
            func.count(), func.coalesce(func.sum(per_customer.c.orders), 0),
            func.sum(case((per_customer.c.orders >= 2, 1), else_=0)),
            func.sum(case((per_customer.c.returned >= 2, 1), else_=0)),
            func.coalesce(func.sum(per_customer.c.value), 0),
        )).one()
        unique, orders_with_customer, repeaters, multi_returners, value = int(agg[0] or 0), int(agg[1] or 0), int(agg[2] or 0), int(agg[3] or 0), float(agg[4] or 0)
        new_customers = self.db.execute(
            select(func.count()).select_from(per_customer).join(first, first.c.phone_id == per_customer.c.phone_id)
            .where(first.c.first_at >= self.scope.start, first.c.first_at < self.scope.end)
        ).scalar() or 0

        growth_src = select(self._bucket(first.c.first_at).label("bucket")).where(
            first.c.first_at >= self.scope.start, first.c.first_at < self.scope.end).subquery()
        growth = {key: {"bucket": key, "new_customers": 0} for key in bucket_keys(self.scope.start, self.scope.end, self.scope.tz, self.scope.granularity)}
        for bucket, n in self.db.execute(select(growth_src.c.bucket, func.count()).group_by(growth_src.c.bucket)).all():
            if bucket in growth:
                growth[bucket]["new_customers"] += n

        top_rows = self.db.execute(
            select(per_customer).order_by(per_customer.c.orders.desc(), per_customer.c.value.desc()).limit(10)).all()
        problem_rows = self.db.execute(
            select(per_customer).where(per_customer.c.returned >= 2)
            .order_by(per_customer.c.returned.desc(), per_customer.c.orders.desc()).limit(10)).all()
        ids = {row.phone_id for row in (*top_rows, *problem_rows)}
        phones = dict(self.db.execute(select(PhoneIdentifier.id, PhoneIdentifier.phone).where(PhoneIdentifier.id.in_(ids))).all()) if ids else {}
        names: dict[UUID, str] = {}
        if ids:
            for pid, fn, ln in self.db.execute(
                select(Order.phone_identifier_id, Order.first_name, Order.last_name)
                .where(*self._scope_conditions(Order), Order.phone_identifier_id.in_(ids))
                .order_by(Order.created_at.desc())
            ).all():
                names.setdefault(pid, f"{fn} {ln}".strip())

        def customer_row(row):
            return {"customer_key": str(row.phone_id)[:8], "phone_masked": mask_phone(phones.get(row.phone_id)),
                    "name": names.get(row.phone_id), "orders": int(row.orders), "value": round(float(row.value), 2),
                    "delivered": int(row.delivered or 0), "returned": int(row.returned or 0), "cancelled": int(row.cancelled or 0)}

        return {
            "unique_customers": unique,
            "new_customers": int(new_customers),
            "returning_customers": max(0, unique - int(new_customers)),
            "repeat_customers": repeaters,
            "repeat_customer_rate": rate(repeaters, unique),
            "avg_orders_per_customer": round(orders_with_customer / unique, 2) if unique else None,
            "avg_customer_value": round(value / unique, 2) if unique else None,
            "currency": primary,
            "orders_without_customer": max(0, totals["total_orders"] - orders_with_customer),
            "multi_return_customers": multi_returners,
            "growth": list(growth.values()),
            "top_customers": [customer_row(r) for r in top_rows],
            "multi_return_list": [customer_row(r) for r in problem_rows],
        }

    # ---------------------------------------------------------- products --
    def products(self) -> dict[str, Any]:
        c = self.cohort()
        totals = self._memo("order_totals", lambda: self._order_totals(self.scope))
        primary = totals["primary_currency"]
        key = self.product_key(OrderItem.sku, OrderItem.product_name)
        lines = (
            select(key.label("key"), OrderItem.product_name.label("name"), OrderItem.sku.label("sku"), OrderItem.quantity.label("qty"),
                   case((c.c.currency == primary, OrderItem.quantity * OrderItem.unit_price), else_=0).label("value"),
                   c.c.id.label("order_id"), c.c.status.label("status"), c.c.bucket.label("bucket"))
            .select_from(c).join(OrderItem, OrderItem.order_id == c.c.id).subquery()
        )
        rows = self.db.execute(
            select(lines.c.key, func.max(lines.c.name), func.max(lines.c.sku), func.sum(lines.c.qty), func.coalesce(func.sum(lines.c.value), 0),
                   func.count(distinct(lines.c.order_id)),
                   func.count(distinct(case((lines.c.status == OrderStatus.DELIVERED, lines.c.order_id), else_=None))),
                   func.count(distinct(case((lines.c.status == OrderStatus.RETURNED, lines.c.order_id), else_=None))))
            .group_by(lines.c.key)
        ).all()
        products = []
        for k, name, sku, units, value, orders, delivered, returned in rows:
            terminal = int(delivered) + int(returned)
            products.append({"key": k, "name": name, "sku": sku, "units": int(units or 0), "value": round(float(value), 2),
                             "orders": int(orders), "delivered_orders": int(delivered), "returned_orders": int(returned),
                             "return_rate": rate(int(returned), terminal) if terminal >= PRODUCT_RETURN_MIN_SAMPLE else None})
        by_units = sorted(products, key=lambda p: (-p["units"], -p["value"]))[:20]
        by_value = sorted(products, key=lambda p: (-p["value"], -p["units"]))[:20]
        by_returns = sorted((p for p in products if p["return_rate"] is not None), key=lambda p: -p["return_rate"])[:10]
        top_keys = [p["key"] for p in by_units[:5]]
        trend = {b: {"bucket": b, **{k: 0 for k in top_keys}} for b in bucket_keys(self.scope.start, self.scope.end, self.scope.tz, self.scope.granularity)}
        if top_keys:
            for bucket, k, units in self.db.execute(
                select(lines.c.bucket, lines.c.key, func.sum(lines.c.qty)).where(lines.c.key.in_(top_keys)).group_by(lines.c.bucket, lines.c.key)
            ).all():
                if bucket in trend:
                    trend[bucket][k] = int(units or 0)
        return {
            "currency": primary,
            "distinct_products": len(products),
            "units_sold": sum(p["units"] for p in products),
            "top_by_units": by_units,
            "top_by_value": by_value,
            "highest_return_rate": by_returns,
            "return_rate_min_sample": PRODUCT_RETURN_MIN_SAMPLE,
            "trend_keys": [{"key": p["key"], "name": p["name"]} for p in by_units[:5]],
            "trend": list(trend.values()),
            "stock": self._memo("inventory", self.inventory)["summary"],
        }

    # --------------------------------------------------------- inventory --
    def inventory(self) -> dict[str, Any]:
        if "inventory" in self._cache:
            return self._cache["inventory"]
        product_filter = [Product.merchant_id == self.scope.merchant_id]
        if self.scope.store_id is not None:
            product_filter.append(Product.store_id == self.scope.store_id)
        env_warehouses = (select(CarrierWarehouse.id).join(CarrierAccount, CarrierAccount.id == CarrierWarehouse.carrier_account_id)
                          .where(CarrierAccount.environment == self.scope.environment,
                                 CarrierAccount.merchant_id == self.scope.merchant_id))
        location = or_(StockLevel.warehouse_id.is_(None), StockLevel.warehouse_id.in_(env_warehouses))
        stock = (select(StockLevel.product_id.label("product_id"), func.sum(StockLevel.on_hand).label("on_hand"),
                        func.sum(StockLevel.reserved).label("reserved"), func.sum(StockLevel.inbound).label("inbound"))
                 .where(location).group_by(StockLevel.product_id).subquery())
        rows = self.db.execute(
            select(Product.id, Product.store_id, Product.sku, Product.name, Product.fulfillment,
                   func.coalesce(stock.c.on_hand, 0), func.coalesce(stock.c.reserved, 0), func.coalesce(stock.c.inbound, 0),
                   (stock.c.product_id.is_not(None)).label("tracked"))
            .select_from(Product).outerjoin(stock, stock.c.product_id == Product.id).where(*product_filter)
        ).all()
        # Sales velocity: same window and statuses as the low-stock notifier.
        since = self.now - timedelta(days=SALES_WINDOW_DAYS)
        velocity_rows = self.db.execute(
            select(Order.store_id, OrderItem.sku, func.sum(OrderItem.quantity))
            .join(Order, Order.id == OrderItem.order_id)
            .where(*self._scope_conditions(Order), Order.created_at >= since,
                   Order.status.in_((OrderStatus.SHIPPED, OrderStatus.DELIVERED)), OrderItem.sku.is_not(None))
            .group_by(Order.store_id, OrderItem.sku)
        ).all()
        velocity: dict[tuple, float] = defaultdict(float)
        for store_id, sku, units in velocity_rows:
            k = InventoryService.normalize_sku(sku)
            if k:
                velocity[(store_id, k)] += int(units or 0) / SALES_WINDOW_DAYS
        store_ids = {r[1] for r in rows}
        low_days = dict(self.db.execute(select(ShippingSettings.store_id, ShippingSettings.low_stock_days)
                                        .where(ShippingSettings.store_id.in_(store_ids))).all()) if store_ids else {}
        items = []
        totals = {"products": 0, "tracked_products": 0, "on_hand": 0, "reserved": 0, "available": 0, "inbound": 0,
                  "out_of_stock": 0, "low_stock": 0, "insufficient_history": 0}
        for pid, store_id, sku, name, fulfillment, on_hand, reserved, inbound, tracked in rows:
            available = int(on_hand) - int(reserved)
            daily = velocity.get((store_id, InventoryService.normalize_sku(sku)), 0.0)
            days_left = round(available / daily, 1) if daily > 0 and available > 0 else None
            threshold = int(low_days.get(store_id, 5))
            state = "out_of_stock" if available <= 0 else ("low_stock" if days_left is not None and days_left < threshold else "ok")
            totals["products"] += 1
            totals["tracked_products"] += 1 if tracked else 0
            totals["on_hand"] += int(on_hand)
            totals["reserved"] += int(reserved)
            totals["available"] += max(0, available)
            totals["inbound"] += int(inbound)
            if state == "out_of_stock":
                totals["out_of_stock"] += 1
            elif state == "low_stock":
                totals["low_stock"] += 1
            if daily <= 0:
                totals["insufficient_history"] += 1
            items.append({"product_id": str(pid), "sku": sku, "name": name, "fulfillment": fulfillment, "tracked": bool(tracked),
                          "on_hand": int(on_hand), "reserved": int(reserved), "available": available, "inbound": int(inbound),
                          "daily_velocity": round(daily, 2) if daily > 0 else None, "days_of_stock": days_left,
                          "low_stock_days": threshold, "state": state})
        order = {"out_of_stock": 0, "low_stock": 1, "ok": 2}
        items.sort(key=lambda i: (order[i["state"]], i["days_of_stock"] if i["days_of_stock"] is not None else 1e9, i["name"]))
        product_ids = [r[0] for r in rows]
        movement_series = {b: {"bucket": b, "shipment": 0, "return": 0, "deposit": 0, "adjustment": 0, "sync": 0}
                           for b in bucket_keys(self.scope.start, self.scope.end, self.scope.tz, self.scope.granularity)}
        if product_ids:
            mv = (select(self._bucket(StockMovement.occurred_at).label("bucket"), StockMovement.reason.label("reason"), StockMovement.delta.label("delta"))
                  .where(StockMovement.product_id.in_(select(Product.id).where(*product_filter)),
                         or_(StockMovement.warehouse_id.is_(None), StockMovement.warehouse_id.in_(env_warehouses)),
                         StockMovement.occurred_at >= self.scope.start, StockMovement.occurred_at < self.scope.end).subquery())
            for bucket, reason, delta in self.db.execute(select(mv.c.bucket, mv.c.reason, func.sum(mv.c.delta)).group_by(mv.c.bucket, mv.c.reason)).all():
                if bucket in movement_series and reason in movement_series[bucket]:
                    movement_series[bucket][reason] += int(delta or 0)
        result = {
            "snapshot_at": self.now.isoformat(),
            "summary": totals,
            "items": items[:50],
            "items_total": len(items),
            "sales_window_days": SALES_WINDOW_DAYS,
            "movements": list(movement_series.values()),
            "environment_rule": "merchant_location_shared_carrier_warehouses_per_environment",
        }
        self._cache["inventory"] = result
        return result

    # --------------------------------------------------------- geography --
    def geography(self) -> dict[str, Any]:
        c = self.cohort()
        totals = self._memo("order_totals", lambda: self._order_totals(self.scope))
        primary = totals["primary_currency"]
        rows = self.db.execute(
            select(AddressIdentifier.wilaya, c.c.status, func.count(),
                   func.coalesce(func.sum(case((c.c.currency == primary, c.c.amount), else_=0)), 0))
            .select_from(c).outerjoin(AddressIdentifier, AddressIdentifier.id == c.c.address_id)
            .group_by(AddressIdentifier.wilaya, c.c.status)
        ).all()
        regions: dict[str, dict[str, Any]] = {}
        code_cache: dict[str | None, str | None] = {}

        def region(text):
            if text not in code_cache:
                code_cache[text] = resolve_wilaya(text)
            code = code_cache[text] or "unknown"
            return regions.setdefault(code, {"code": code, "name": wilaya_name(code) if code != "unknown" else None,
                                             "orders": 0, "value": 0.0, "delivered_orders": 0, "returned_orders": 0,
                                             "customers": 0, "shipments": 0, "delivered_shipments": 0, "returned_shipments": 0,
                                             "_timed": 0, "_seconds": 0.0})

        for wilaya, status, n, value in rows:
            entry = region(wilaya)
            entry["orders"] += n
            entry["value"] += float(value)
            sv = status.value if isinstance(status, OrderStatus) else str(status)
            if sv == "delivered":
                entry["delivered_orders"] += n
            elif sv == "returned":
                entry["returned_orders"] += n
        pairs = self.db.execute(
            select(AddressIdentifier.wilaya, c.c.phone_id).select_from(c)
            .outerjoin(AddressIdentifier, AddressIdentifier.id == c.c.address_id)
            .where(c.c.phone_id.is_not(None)).distinct()
        ).all()
        seen: dict[str, set] = defaultdict(set)
        for wilaya, phone_id in pairs:
            entry = region(wilaya)
            seen[entry["code"]].add(phone_id)
        for code, ids in seen.items():
            regions[code]["customers"] = len(ids)
        s = self._shipment_cohort()
        ship_rows = self.db.execute(
            select(AddressIdentifier.wilaya, s.c.status_class, func.count(), func.count(s.c.transit_seconds), func.coalesce(func.sum(s.c.transit_seconds), 0))
            .select_from(s).join(Order, Order.id == s.c.order_id)
            .outerjoin(AddressIdentifier, AddressIdentifier.id == Order.address_identifier_id)
            .group_by(AddressIdentifier.wilaya, s.c.status_class)
        ).all()
        for wilaya, status_class, n, timed, seconds in ship_rows:
            entry = region(wilaya)
            entry["shipments"] += n
            if status_class == "delivered":
                entry["delivered_shipments"] += n
            elif status_class == "returned":
                entry["returned_shipments"] += n
            entry["_timed"] += int(timed)
            entry["_seconds"] += float(seconds)
        out = []
        for entry in regions.values():
            terminal = entry["delivered_shipments"] + entry["returned_shipments"]
            entry["value"] = round(entry["value"], 2)
            entry["shipment_terminal"] = terminal
            entry["delivery_success_rate"] = rate(entry["delivered_shipments"], terminal)
            entry["return_rate"] = rate(entry["returned_shipments"], terminal)
            entry["avg_dispatch_to_delivery_seconds"] = _avg_seconds(entry.pop("_seconds"), entry.pop("_timed"))
            entry["low_sample"] = terminal < MIN_SAMPLE
            out.append(entry)
        out.sort(key=lambda e: (e["code"] == "unknown", -e["orders"]))
        return {"currency": primary, "regions": out,
                "unknown_orders": regions.get("unknown", {}).get("orders", 0),
                "normalization": "wilaya text resolved to official code; ambiguous or missing values are grouped as unknown"}

    # ---------------------------------------------------------- insights --
    def insights(self) -> list[dict[str, Any]]:
        """Deterministic, explainable observations. Each one names its metric,
        comparison and sample, and only fires above a minimum sample size."""
        out: list[dict[str, Any]] = []
        ship = self._memo("shipping_full", self.shipping)
        prev = ship["previous"]
        if (ship["terminal"] >= MIN_SAMPLE and prev["terminal"] >= MIN_SAMPLE
                and ship["delivery_success_rate"] is not None and prev["delivery_success_rate"] is not None):
            diff = ship["delivery_success_rate"] - prev["delivery_success_rate"]
            if abs(diff) >= 5:
                out.append({"id": "delivery_rate_change", "severity": "warning" if diff < 0 else "positive",
                            "metric": "shipment_delivery_rate", "comparison": "previous_period",
                            "params": {"current": ship["delivery_success_rate"], "previous": prev["delivery_success_rate"],
                                       "diff_pp": round(diff, 1), "sample": ship["terminal"]},
                            "drilldown": {"tab": "shipments"}})
        overall_return = ship["return_rate"]
        if overall_return is not None and ship["terminal"] >= MIN_SAMPLE:
            for carrier in ship["carriers"]:
                if carrier["terminal"] >= MIN_SAMPLE and carrier["return_rate"] is not None and carrier["return_rate"] >= overall_return + 10:
                    out.append({"id": "carrier_high_return", "severity": "warning", "metric": "shipment_return_rate",
                                "comparison": "all_carriers_same_period",
                                "params": {"carrier": carrier["name"] or carrier["carrier_code"] or carrier["fulfillment"],
                                           "rate": carrier["return_rate"], "overall": overall_return, "sample": carrier["terminal"]},
                                "drilldown": {"tab": "shipments"}})
        conf = self._memo("confirmation_full", self.confirmation)
        cur_t, prev_t = conf["avg_seconds_to_confirmation"], conf["previous"]["avg_seconds_to_confirmation"]
        if cur_t and prev_t and conf["timed_confirmations"] >= MIN_SAMPLE and cur_t >= prev_t * 1.25:
            out.append({"id": "confirmation_slower", "severity": "warning", "metric": "time_to_confirmation",
                        "comparison": "previous_period",
                        "params": {"current_seconds": cur_t, "previous_seconds": prev_t,
                                   "change_pct": change_pct(cur_t, prev_t), "sample": conf["timed_confirmations"]},
                        "drilldown": {"tab": "confirmation"}})
        if conf["waiting_too_long"]["total"] > 0:
            out.append({"id": "confirmation_backlog", "severity": "warning", "metric": "waiting_too_long",
                        "comparison": "snapshot",
                        "params": {"count": conf["waiting_too_long"]["total"], "hours": STALE_CONFIRMATION_HOURS},
                        "drilldown": {"tab": "orders", "status": "pending"}})
        inv = self._memo("inventory", self.inventory)
        if inv["summary"]["out_of_stock"] or inv["summary"]["low_stock"]:
            names = [i["name"] for i in inv["items"] if i["state"] != "ok"][:3]
            out.append({"id": "stock_attention", "severity": "warning", "metric": "available_stock", "comparison": "snapshot",
                        "params": {"out_of_stock": inv["summary"]["out_of_stock"], "low_stock": inv["summary"]["low_stock"], "examples": names},
                        "drilldown": {"tab": "inventory"}})
        geo = self._memo("geography_full", self.geography)
        geo_total_terminal = sum(r["shipment_terminal"] for r in geo["regions"])
        geo_returned = sum(r["returned_shipments"] for r in geo["regions"])
        geo_rate = rate(geo_returned, geo_total_terminal)
        if geo_rate is not None and geo_total_terminal >= MIN_SAMPLE:
            for region in geo["regions"]:
                if region["code"] != "unknown" and region["shipment_terminal"] >= MIN_SAMPLE and region["return_rate"] is not None and region["return_rate"] >= geo_rate + 10:
                    out.append({"id": "wilaya_high_return", "severity": "warning", "metric": "shipment_return_rate",
                                "comparison": "all_wilayas_same_period",
                                "params": {"wilaya": region["code"], "rate": region["return_rate"], "overall": geo_rate, "sample": region["shipment_terminal"]},
                                "drilldown": {"tab": "shipments"}})
        risk = self._memo("risk_full", self.risk)
        if risk["evaluated"] >= MIN_SAMPLE:
            for signal in risk["signals"][:3]:
                if signal["share"] is not None and signal["share"] >= 30:
                    out.append({"id": "risk_signal_share", "severity": "info", "metric": "risk_signals", "comparison": "same_period",
                                "params": {"signal": signal["signal"], "share": signal["share"], "orders": signal["orders"], "sample": risk["evaluated"]},
                                "drilldown": {"tab": "orders", "decision": "review"}})
        return out

    # Section results reused by insights when both are requested.
    def _section(self, name: str):
        return self._memo(f"{name}_full", getattr(self, name))

