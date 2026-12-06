"""Exact history of previous orders that share an order's phone number.

Counts are by PHONE (``phone_identifier_id``), never "this customer": a phone can
be shared by several people, so the label stays "previous orders with the same
number". Scope is the order's merchant and environment (all stores of the
merchant); the order itself is excluded.

Each previous order is counted exactly once, in its final state:

* ``delivered`` / ``returned`` / ``cancelled`` - the ``OrderOutcome`` status when
  the order has one (the merchant/carrier-reported result wins), otherwise the
  ``Order.status`` when that is already DELIVERED / RETURNED / CANCELLED.
* ``open`` - everything else: PENDING, CONFIRMED or SHIPPED with no outcome yet.

``delivered + returned + cancelled + open == previous_orders`` always holds.
"""
from sqlalchemy import case, func
from sqlalchemy.orm import Session

from app.models.enums import OrderStatus
from app.models.order import Order
from app.models.order_outcome import OrderOutcome
from app.schemas.order import CustomerHistory


def customer_history(db: Session, order: Order) -> CustomerHistory | None:
    """One aggregated query; ``None`` when the order has no phone identifier."""
    if order.phone_identifier_id is None:
        return None
    final = case(
        (OrderOutcome.outcome_status.is_not(None), OrderOutcome.outcome_status),
        (Order.status == OrderStatus.DELIVERED, "delivered"),
        (Order.status == OrderStatus.RETURNED, "returned"),
        (Order.status == OrderStatus.CANCELLED, "cancelled"),
        else_="open",
    )

    def count(state: str):
        return func.coalesce(func.sum(case((final == state, 1), else_=0)), 0)

    row = db.query(
        func.count(Order.id),
        count("delivered"), count("returned"), count("cancelled"), count("open"),
    ).outerjoin(OrderOutcome, OrderOutcome.order_id == Order.id).filter(
        Order.phone_identifier_id == order.phone_identifier_id,
        Order.merchant_id == order.merchant_id,
        Order.environment == order.environment,
        Order.id != order.id,
    ).one()
    total, delivered, returned, cancelled, still_open = (int(value or 0) for value in row)
    return CustomerHistory(previous_orders=total, delivered=delivered, returned=returned,
                           cancelled=cancelled, open=still_open)
