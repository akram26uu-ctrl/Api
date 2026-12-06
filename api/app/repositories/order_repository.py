from datetime import datetime, timedelta, timezone
from uuid import UUID

from sqlalchemy import and_, exists, func, or_, select, true
from sqlalchemy.orm import Session

from app.core.outcomes import BAD_OUTCOME_STATUSES, NON_BAD_REASONS
from app.models.enums import MerchantStatus, OrderStatus
from app.models.merchant import Merchant
from app.models.order import Order
from app.models.order_confirmation_attempt import OrderConfirmationAttempt
from app.models.order_outcome import OrderOutcome

# Minimum merchant age before its outcomes may influence cross-merchant
# (global) reputation. Blocks fresh throw-away accounts from poisoning the
# network reputation of an arbitrary phone/device/IP.
GLOBAL_REPUTATION_MIN_MERCHANT_AGE_DAYS = 14


def _bad_outcome_condition():
    """SQL form of app.core.outcomes.is_bad_outcome for an OrderOutcome join."""
    return and_(
        OrderOutcome.outcome_status.in_(tuple(BAD_OUTCOME_STATUSES)),
        or_(OrderOutcome.reason.is_(None), OrderOutcome.reason.not_in(tuple(NON_BAD_REASONS))),
    )


def _local_bad_order_condition():
    """Order-level form of app.core.outcomes.is_bad_outcome for merchant-local
    history: a cancelled/returned order, unless its outcome reason explains it
    without blaming the buyer (stock, Ordium's own decision)."""
    explained = exists().where(
        OrderOutcome.order_id == Order.id,
        OrderOutcome.reason.in_(tuple(NON_BAD_REASONS)),
    )
    return and_(Order.status.in_((OrderStatus.CANCELLED, OrderStatus.RETURNED)), ~explained)


def _trusted_merchant_scope(statement):
    cutoff = datetime.now(timezone.utc) - timedelta(days=GLOBAL_REPUTATION_MIN_MERCHANT_AGE_DAYS)
    return statement.join(Merchant, Merchant.id == Order.merchant_id).where(
        Merchant.status == MerchantStatus.ACTIVE,
        Merchant.created_at <= cutoff,
    )


class OrderRepository:
    def __init__(self, db: Session):
        self.db = db

    def get_by_id(
        self,
        order_id: UUID,
    ) -> Order | None:
        statement = select(Order).where(
            Order.id == order_id,
        )

        return self.db.scalar(statement)

    def get_by_context(
        self,
        order_id: UUID,
        *,
        merchant_id: UUID,
        environment: str,
    ) -> Order | None:
        statement = select(Order).where(
            Order.id == order_id,
            Order.merchant_id == merchant_id,
            Order.environment == environment,
        )
        return self.db.scalar(statement)

    def get_by_external_id(
        self,
        merchant_id: UUID,
        external_order_id: str,
        environment: str = "live",
        store_id: UUID | None = None,
    ) -> Order | None:
        statement = select(Order).where(
            Order.merchant_id == merchant_id,
            Order.environment == environment,
            Order.external_order_id == external_order_id,
            Order.store_id == store_id,
        )

        return self.db.scalar(statement)

    def count_customer_orders(
        self,
        merchant_id: UUID,
        customer_id: UUID,
        exclude_order_id: UUID | None = None,
        environment: str = "live",
    ) -> int:
        statement = select(
            func.count(Order.id),
        ).where(
            Order.merchant_id == merchant_id,
            Order.environment == environment,
            Order.customer_id == customer_id,
        )

        if exclude_order_id is not None:
            statement = statement.where(
                Order.id != exclude_order_id,
            )

        return self.db.scalar(statement) or 0

    def customer_outcome_counts(
        self,
        merchant_id: UUID,
        customer_id: UUID | None,
        exclude_order_id: UUID | None = None,
        environment: str = "live",
        phone_identifier_id: UUID | None = None,
    ) -> tuple[int, int, int]:
        """(previous orders, orders with a known outcome, bad orders) in one query.

        "Known outcome" (delivered, or a bad cancel/return) is the denominator
        of the cancel/return rate: pending or in-transit orders say nothing
        about the buyer yet, and counting them let a fraudster dilute their own
        rate by placing more orders.

        With ``phone_identifier_id`` the history is the customer's orders plus
        every order placed on that phone: a new name typed on the same number
        is a new customer record, and must not start with a clean history.
        """
        identities = []
        if customer_id is not None:
            identities.append(Order.customer_id == customer_id)
        if phone_identifier_id is not None:
            identities.append(Order.phone_identifier_id == phone_identifier_id)
        if not identities:
            return 0, 0, 0
        bad = _local_bad_order_condition()
        statement = select(
            func.count(Order.id),
            func.count(Order.id).filter(or_(Order.status == OrderStatus.DELIVERED, bad)),
            func.count(Order.id).filter(bad),
        ).where(
            Order.merchant_id == merchant_id,
            Order.environment == environment,
            or_(*identities),
        )
        if exclude_order_id is not None:
            statement = statement.where(Order.id != exclude_order_id)
        previous, finalized, bad_count = self.db.execute(statement).one()
        return int(previous or 0), int(finalized or 0), int(bad_count or 0)

    def buyer_outcome_history(
        self,
        merchant_id: UUID,
        customer_id: UUID,
        phone_identifier_id: UUID,
        exclude_order_id: UUID | None = None,
        environment: str = "live",
    ) -> tuple[int, int]:
        """(delivered, bad) orders of this customer on this phone at this merchant.

        Both must match: a known-good phone typed under someone else's name is
        not that buyer's history.
        """
        bad = _local_bad_order_condition()
        statement = select(
            func.count(Order.id).filter(Order.status == OrderStatus.DELIVERED),
            func.count(Order.id).filter(bad),
        ).where(
            Order.merchant_id == merchant_id,
            Order.environment == environment,
            Order.customer_id == customer_id,
            Order.phone_identifier_id == phone_identifier_id,
        )
        if exclude_order_id is not None:
            statement = statement.where(Order.id != exclude_order_id)
        delivered, bad_count = self.db.execute(statement).one()
        return int(delivered or 0), int(bad_count or 0)

    def count_phone_orders(
        self,
        merchant_id: UUID,
        phone_identifier_id: UUID,
        exclude_order_id: UUID | None = None,
        environment: str = "live",
    ) -> int:
        statement = select(
            func.count(Order.id),
        ).where(
            Order.merchant_id == merchant_id,
            Order.environment == environment,
            Order.phone_identifier_id == phone_identifier_id,
        )

        if exclude_order_id is not None:
            statement = statement.where(
                Order.id != exclude_order_id,
            )

        return self.db.scalar(statement) or 0

    def count_device_orders(
        self,
        merchant_id: UUID,
        device_identifier_id: UUID,
        exclude_order_id: UUID | None = None,
        environment: str = "live",
    ) -> int:
        statement = select(
            func.count(Order.id),
        ).where(
            Order.merchant_id == merchant_id,
            Order.environment == environment,
            Order.device_identifier_id == device_identifier_id,
        )

        if exclude_order_id is not None:
            statement = statement.where(
                Order.id != exclude_order_id,
            )

        return self.db.scalar(statement) or 0

    def count_address_orders(
        self,
        merchant_id: UUID,
        address_identifier_id: UUID,
        exclude_order_id: UUID | None = None,
        environment: str = "live",
    ) -> int:
        statement = select(
            func.count(Order.id),
        ).where(
            Order.merchant_id == merchant_id,
            Order.environment == environment,
            Order.address_identifier_id == address_identifier_id,
        )

        if exclude_order_id is not None:
            statement = statement.where(
                Order.id != exclude_order_id,
            )

        return self.db.scalar(statement) or 0

    def count_distinct_customers_for_phone(
        self,
        merchant_id: UUID,
        phone_identifier_id: UUID,
        exclude_order_id: UUID | None = None,
        environment: str = "live",
        exclude_customer_id: UUID | None = None,
    ) -> int:
        statement = select(
            func.count(
                func.distinct(Order.customer_id),
            )
        ).where(
            Order.merchant_id == merchant_id,
            Order.environment == environment,
            Order.phone_identifier_id == phone_identifier_id,
            Order.customer_id.is_not(None),
        )

        if exclude_order_id is not None:
            statement = statement.where(
                Order.id != exclude_order_id,
            )

        if exclude_customer_id is not None:
            statement = statement.where(Order.customer_id.is_distinct_from(exclude_customer_id))
        return self.db.scalar(statement) or 0

    def count_distinct_phones_for_device(
        self,
        merchant_id: UUID,
        device_identifier_id: UUID,
        exclude_order_id: UUID | None = None,
        environment: str = "live",
        exclude_phone_identifier_id: UUID | None = None,
    ) -> int:
        statement = select(
            func.count(
                func.distinct(Order.phone_identifier_id),
            )
        ).where(
            Order.merchant_id == merchant_id,
            Order.environment == environment,
            Order.device_identifier_id == device_identifier_id,
            Order.phone_identifier_id.is_not(None),
        )

        if exclude_order_id is not None:
            statement = statement.where(
                Order.id != exclude_order_id,
            )

        if exclude_phone_identifier_id is not None:
            statement = statement.where(Order.phone_identifier_id.is_distinct_from(exclude_phone_identifier_id))
        return self.db.scalar(statement) or 0

    def count_orders_since(
        self,
        merchant_id: UUID,
        since: datetime,
        exclude_order_id: UUID | None = None,
        environment: str = "live",
        until: datetime | None = None,
    ) -> int:
        statement = select(
            func.count(Order.id),
        ).where(
            Order.merchant_id == merchant_id,
            Order.environment == environment,
            Order.created_at >= since,
        )

        if exclude_order_id is not None:
            statement = statement.where(
                Order.id != exclude_order_id,
            )

        if until is not None:
            statement = statement.where(Order.created_at <= until)
        return self.db.scalar(statement) or 0

    def count_orders_in_ranges(
        self,
        merchant_id: UUID,
        ranges: list[tuple[datetime, datetime]],
        environment: str = "live",
    ) -> int:
        if not ranges:
            return 0
        statement = select(func.count(Order.id)).where(
            Order.merchant_id == merchant_id,
            Order.environment == environment,
            or_(*(and_(Order.created_at >= start, Order.created_at < end) for start, end in ranges)),
        )
        return self.db.scalar(statement) or 0

    def customer_device_history(
        self,
        merchant_id: UUID,
        customer_id: UUID,
        device_identifier_id: UUID,
        exclude_order_id: UUID | None = None,
        environment: str = "live",
        before: datetime | None = None,
    ) -> tuple[int, int, int]:
        """(previous orders, of which with any device, of which on this device).

        ``before`` keeps it to orders placed earlier: when an older order is
        re-assessed, the devices of *later* orders must not make its own
        device look new."""
        statement = select(
            func.count(Order.id),
            func.count(Order.id).filter(Order.device_identifier_id.is_not(None)),
            func.count(Order.id).filter(Order.device_identifier_id == device_identifier_id),
        ).where(
            Order.merchant_id == merchant_id,
            Order.environment == environment,
            Order.customer_id == customer_id,
        )
        if exclude_order_id is not None:
            statement = statement.where(Order.id != exclude_order_id)
        if before is not None:
            statement = statement.where(Order.created_at <= before)
        total, with_device, on_device = self.db.execute(statement).one()
        return int(total or 0), int(with_device or 0), int(on_device or 0)

    def count_distinct_customers_for_ip(
        self,
        merchant_id: UUID,
        ip_address: str,
        exclude_order_id: UUID | None = None,
        environment: str = "live",
        since: datetime | None = None,
        exclude_customer_id: UUID | None = None,
        until: datetime | None = None,
    ) -> int:
        statement = select(
            func.count(
                func.distinct(Order.customer_id),
            )
        ).where(
            Order.merchant_id == merchant_id,
            Order.environment == environment,
            Order.ip_address == ip_address,
            Order.customer_id.is_not(None),
        )

        if since is not None:
            statement = statement.where(Order.created_at >= since)

        if exclude_order_id is not None:
            statement = statement.where(
                Order.id != exclude_order_id,
            )

        if exclude_customer_id is not None:
            statement = statement.where(Order.customer_id.is_distinct_from(exclude_customer_id))
        if until is not None:
            statement = statement.where(Order.created_at <= until)
        return self.db.scalar(statement) or 0

    def count_orders_for_ip_since(
        self,
        merchant_id: UUID,
        ip_address: str,
        since: datetime,
        exclude_order_id: UUID | None = None,
        environment: str = "live",
        until: datetime | None = None,
    ) -> int:
        statement = select(
            func.count(Order.id),
        ).where(
            Order.merchant_id == merchant_id,
            Order.environment == environment,
            Order.ip_address == ip_address,
            Order.created_at >= since,
        )

        if exclude_order_id is not None:
            statement = statement.where(
                Order.id != exclude_order_id,
            )

        if until is not None:
            statement = statement.where(Order.created_at <= until)
        return self.db.scalar(statement) or 0


    def count_recent_similar_orders(
        self,
        merchant_id: UUID,
        environment: str,
        phone_identifier_id: UUID | None,
        address_identifier_id: UUID | None,
        total_amount,
        since: datetime,
        exclude_order_id: UUID | None = None,
        until: datetime | None = None,
    ) -> int:
        """Earlier orders that look like the same purchase placed again.

        Same phone and same total inside the window, delivered to the same
        address or at least the same wilaya: a shopper who submits twice
        often retypes the street differently, so an exact address match
        missed most real duplicates.
        """
        from app.models.address_identifier import AddressIdentifier

        conditions = [
            Order.merchant_id == merchant_id,
            Order.environment == environment,
            Order.phone_identifier_id == phone_identifier_id,
            Order.total_amount == total_amount,
            Order.created_at >= since,
        ]
        if address_identifier_id is not None:
            current_wilaya = (
                select(AddressIdentifier.wilaya)
                .where(AddressIdentifier.id == address_identifier_id)
                .scalar_subquery()
            )
            same_wilaya = (
                select(AddressIdentifier.id)
                .where(
                    AddressIdentifier.id == Order.address_identifier_id,
                    AddressIdentifier.wilaya == current_wilaya,
                )
                .exists()
            )
            conditions.append(or_(Order.address_identifier_id == address_identifier_id, same_wilaya))

        statement = select(func.count(Order.id)).where(*conditions)

        if exclude_order_id is not None:
            statement = statement.where(Order.id != exclude_order_id)

        if until is not None:
            statement = statement.where(Order.created_at <= until)
        return self.db.scalar(statement) or 0

    def count_distinct_phones_for_ip_since(
        self,
        merchant_id: UUID,
        ip_address: str,
        since: datetime,
        environment: str = "live",
        exclude_order_id: UUID | None = None,
        exclude_phone_identifier_id: UUID | None = None,
        until: datetime | None = None,
    ) -> int:
        statement = select(
            func.count(func.distinct(Order.phone_identifier_id))
        ).where(
            Order.merchant_id == merchant_id,
            Order.environment == environment,
            Order.ip_address == ip_address,
            Order.created_at >= since,
            Order.phone_identifier_id.is_not(None),
        )

        if exclude_order_id is not None:
            statement = statement.where(Order.id != exclude_order_id)

        if exclude_phone_identifier_id is not None:
            statement = statement.where(Order.phone_identifier_id.is_distinct_from(exclude_phone_identifier_id))
        if until is not None:
            statement = statement.where(Order.created_at <= until)
        return self.db.scalar(statement) or 0

    def count_customer_orders_since(
        self, merchant_id: UUID, customer_id: UUID, since: datetime,
        exclude_order_id: UUID | None = None, environment: str = "live",
        until: datetime | None = None,
    ) -> int:
        statement = select(func.count(Order.id)).where(
            Order.merchant_id == merchant_id,
            Order.environment == environment,
            Order.customer_id == customer_id,
            Order.created_at >= since,
        )
        if exclude_order_id is not None:
            statement = statement.where(Order.id != exclude_order_id)
        if until is not None:
            statement = statement.where(Order.created_at <= until)
        return self.db.scalar(statement) or 0

    def count_phone_orders_since(
        self, merchant_id: UUID, phone_identifier_id: UUID, since: datetime,
        exclude_order_id: UUID | None = None, environment: str = "live",
        until: datetime | None = None,
    ) -> int:
        statement = select(func.count(Order.id)).where(
            Order.merchant_id == merchant_id,
            Order.environment == environment,
            Order.phone_identifier_id == phone_identifier_id,
            Order.created_at >= since,
        )
        if exclude_order_id is not None:
            statement = statement.where(Order.id != exclude_order_id)
        if until is not None:
            statement = statement.where(Order.created_at <= until)
        return self.db.scalar(statement) or 0

    def count_device_orders_since(
        self, merchant_id: UUID, device_identifier_id: UUID, since: datetime,
        exclude_order_id: UUID | None = None, environment: str = "live",
        until: datetime | None = None,
    ) -> int:
        statement = select(func.count(Order.id)).where(
            Order.merchant_id == merchant_id,
            Order.environment == environment,
            Order.device_identifier_id == device_identifier_id,
            Order.created_at >= since,
        )
        if exclude_order_id is not None:
            statement = statement.where(Order.id != exclude_order_id)
        if until is not None:
            statement = statement.where(Order.created_at <= until)
        return self.db.scalar(statement) or 0

    def count_distinct_customers_for_address(
        self, merchant_id: UUID, address_identifier_id: UUID,
        exclude_order_id: UUID | None = None, environment: str = "live",
        exclude_customer_id: UUID | None = None,
    ) -> int:
        statement = select(func.count(func.distinct(Order.customer_id))).where(
            Order.merchant_id == merchant_id,
            Order.environment == environment,
            Order.address_identifier_id == address_identifier_id,
            Order.customer_id.is_not(None),
        )
        if exclude_order_id is not None:
            statement = statement.where(Order.id != exclude_order_id)
        if exclude_customer_id is not None:
            statement = statement.where(Order.customer_id.is_distinct_from(exclude_customer_id))
        return self.db.scalar(statement) or 0

    def count_distinct_customers_for_device(
        self, merchant_id: UUID, device_identifier_id: UUID,
        exclude_order_id: UUID | None = None, environment: str = "live",
        exclude_customer_id: UUID | None = None,
    ) -> int:
        statement = select(func.count(func.distinct(Order.customer_id))).where(
            Order.merchant_id == merchant_id,
            Order.environment == environment,
            Order.device_identifier_id == device_identifier_id,
            Order.customer_id.is_not(None),
        )
        if exclude_order_id is not None:
            statement = statement.where(Order.id != exclude_order_id)
        if exclude_customer_id is not None:
            statement = statement.where(Order.customer_id.is_distinct_from(exclude_customer_id))
        return self.db.scalar(statement) or 0

    def related_open_orders(
        self,
        order: Order,
        since: datetime,
        limit: int,
        include_ip: bool = True,
    ) -> list[Order]:
        """Recent orders of the same merchant that are still open and share an
        identifier (customer, phone, device, address, IP) with ``order``."""
        links = [
            column == value
            for column, value in (
                (Order.customer_id, order.customer_id),
                (Order.phone_identifier_id, order.phone_identifier_id),
                (Order.device_identifier_id, order.device_identifier_id),
                (Order.address_identifier_id, order.address_identifier_id),
                (Order.ip_address, order.ip_address if include_ip else None),
            )
            if value
        ]
        if not links:
            return []
        statement = (
            select(Order)
            .where(
                Order.merchant_id == order.merchant_id,
                Order.environment == order.environment,
                Order.id != order.id,
                Order.status == OrderStatus.PENDING,
                Order.created_at >= since,
                or_(*links),
            )
            .order_by(Order.created_at.desc())
            .limit(limit)
        )
        return list(self.db.scalars(statement).all())

    def history_as_of(
        self,
        merchant_id: UUID,
        environment: str,
        as_of: datetime,
        customer_id: UUID | None,
        phone_identifier_id: UUID | None,
        exclude_order_id: UUID | None = None,
    ) -> dict[str, int]:
        """What was known about this buyer at ``as_of``: earlier orders of the
        customer or the phone, and the outcomes recorded *before* ``as_of``.

        Uses the time each outcome was *recorded* (OrderOutcome.created_at)
        rather than the order's current status or the caller-supplied
        occurred_at, so the same numbers come out when it is computed later
        for an old order (backfill) as when it was computed live.
        """
        identities = [
            column == value
            for column, value in ((Order.customer_id, customer_id), (Order.phone_identifier_id, phone_identifier_id))
            if value is not None
        ]
        empty = {"previous_orders": 0, "delivered": 0, "bad": 0, "previous_orders_30d": 0}
        if not identities:
            return empty
        # Recording time, not the (caller-supplied, backdatable) occurred_at.
        known = and_(OrderOutcome.order_id == Order.id, OrderOutcome.created_at <= as_of)
        statement = (
            select(
                func.count(Order.id),
                func.count(Order.id).filter(OrderOutcome.outcome_status == "delivered"),
                func.count(Order.id).filter(_bad_outcome_condition()),
                func.count(Order.id).filter(Order.created_at >= as_of - timedelta(days=30)),
            )
            .outerjoin(OrderOutcome, known)
            .where(
                Order.merchant_id == merchant_id,
                Order.environment == environment,
                Order.created_at <= as_of,
                Order.id != exclude_order_id if exclude_order_id is not None else true(),
                or_(*identities),
            )
        )
        previous, delivered, bad, recent = self.db.execute(statement).one()
        return {
            "previous_orders": int(previous or 0), "delivered": int(delivered or 0),
            "bad": int(bad or 0), "previous_orders_30d": int(recent or 0),
        }

    def merchant_history_as_of(self, merchant_id: UUID, environment: str, as_of: datetime, days: int = 90,
                               exclude_order_id: UUID | None = None) -> dict:
        """The merchant's recent volume and refusal rate, as known at ``as_of``."""
        # Recording time, not the (caller-supplied, backdatable) occurred_at.
        known = and_(OrderOutcome.order_id == Order.id, OrderOutcome.created_at <= as_of)
        bad = _bad_outcome_condition()
        statement = (
            select(
                func.count(Order.id),
                func.count(Order.id).filter(OrderOutcome.outcome_status == "delivered"),
                func.count(Order.id).filter(bad),
            )
            .outerjoin(OrderOutcome, known)
            .where(
                Order.merchant_id == merchant_id,
                Order.environment == environment,
                Order.created_at <= as_of,
                Order.created_at >= as_of - timedelta(days=days),
                Order.id != exclude_order_id if exclude_order_id is not None else true(),
            )
        )
        orders, delivered, bad_count = self.db.execute(statement).one()
        labelled = int(delivered or 0) + int(bad_count or 0)
        return {
            "orders": int(orders or 0),
            "labelled": labelled,
            "bad_rate": (int(bad_count or 0) / labelled) if labelled else None,
        }

    def confirmation_history_as_of(self, merchant_id: UUID, environment: str, as_of: datetime,
                                   phone_identifier_id: UUID | None,
                                   exclude_order_id: UUID | None = None) -> dict[str, int]:
        """Confirmation answers given by this phone before ``as_of``."""
        if phone_identifier_id is None:
            return {"no_answer": 0, "confirmed": 0, "cancelled": 0}
        attempt = OrderConfirmationAttempt
        statement = (
            select(
                func.count(attempt.id).filter(attempt.outcome == "no_answer"),
                func.count(attempt.id).filter(attempt.outcome == "confirmed"),
                func.count(attempt.id).filter(attempt.outcome == "cancelled"),
            )
            .join(Order, Order.id == attempt.order_id)
            .where(
                Order.merchant_id == merchant_id,
                Order.environment == environment,
                Order.phone_identifier_id == phone_identifier_id,
                attempt.created_at <= as_of,
                Order.created_at <= as_of,
                Order.id != exclude_order_id if exclude_order_id is not None else true(),
            )
        )
        no_answer, confirmed, cancelled = self.db.execute(statement).one()
        return {"no_answer": int(no_answer or 0), "confirmed": int(confirmed or 0), "cancelled": int(cancelled or 0)}

    def create(
        self,
        order: Order,
    ) -> Order:
        self.db.add(order)
        self.db.flush()

        return order

    def global_reputation_counts(
        self,
        column,
        value,
        exclude_order_id: UUID | None = None,
        since: datetime | None = None,
    ) -> tuple[int, int, int, int, int]:
        """Cross-merchant history of one identifier (``Order.<column> == value``).

        Returns (labelled orders, merchants that saw it, bad orders, merchants
        with a bad order, merchants with a delivered order). "Labelled" is delivered or a bad cancel/return: an
        outcome explained by stock or by Ordium's own decision says nothing
        about the buyer, so it is in neither the numerator nor the denominator
        (same rule as the merchant-local rate).
        """
        bad = _bad_outcome_condition()
        labelled = or_(OrderOutcome.outcome_status.not_in(tuple(BAD_OUTCOME_STATUSES)), bad)
        statement = (
            select(
                func.count(Order.id).filter(labelled),
                func.count(func.distinct(Order.merchant_id)),
                func.count(Order.id).filter(bad),
                func.count(func.distinct(Order.merchant_id)).filter(bad),
                func.count(func.distinct(Order.merchant_id)).filter(OrderOutcome.outcome_status == "delivered"),
            )
            .outerjoin(OrderOutcome, OrderOutcome.order_id == Order.id)
            .where(
                column == value,
                Order.environment == "live",
                Order.data_origin == "real",
            )
        )
        statement = _trusted_merchant_scope(statement)
        if exclude_order_id is not None:
            statement = statement.where(Order.id != exclude_order_id)
        if since is not None:
            statement = statement.where(Order.created_at >= since)
        labelled_count, merchants, bad_count, bad_merchants, good_merchants = self.db.execute(statement).one()
        return (
            int(labelled_count or 0), int(merchants or 0), int(bad_count or 0),
            int(bad_merchants or 0), int(good_merchants or 0),
        )

    def phone_confirmation_history(
        self,
        merchant_id: UUID,
        phone_identifier_id: UUID,
        exclude_order_id: UUID | None = None,
        environment: str = "live",
    ) -> tuple[int, int]:
        """(orders that never answered a confirmation request, orders that did)
        for this phone at this merchant.

        Answered = a "confirmed" attempt, or the order went on to be
        confirmed / shipped / delivered. Unanswered = a "no_answer" attempt
        and no answer afterwards.
        """
        attempt = OrderConfirmationAttempt
        no_answer = exists().where(attempt.order_id == Order.id, attempt.outcome == "no_answer")
        answered = or_(
            exists().where(attempt.order_id == Order.id, attempt.outcome == "confirmed"),
            Order.status.in_((OrderStatus.CONFIRMED, OrderStatus.SHIPPED, OrderStatus.DELIVERED)),
        )
        statement = select(
            func.count(Order.id).filter(and_(no_answer, ~answered)),
            func.count(Order.id).filter(answered),
        ).where(
            Order.merchant_id == merchant_id,
            Order.environment == environment,
            Order.phone_identifier_id == phone_identifier_id,
        )
        if exclude_order_id is not None:
            statement = statement.where(Order.id != exclude_order_id)
        unanswered, answered_count = self.db.execute(statement).one()
        return int(unanswered or 0), int(answered_count or 0)
