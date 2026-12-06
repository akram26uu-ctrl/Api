"""Editing an order during confirmation (D14–D17).

- Only ``pending`` / ``confirmed`` orders whose shipment has not been sent to a
  carrier can be edited. A shipment still ``pending_dispatch`` (held or due) is
  kept and synced: the carrier payload is built from the order at send time, and
  the stored COD amount, delivery type and stock reservation are updated here.
- Phone and address are never edited in place: the shared identifier rows are
  left alone and the order is linked to a get-or-created identifier (D15).
- Risk is not re-scored; ``edited_after_scoring`` is set instead (D15).
- A positive total change made by the claim holder is kept on the order as
  ``pending_upsell`` and credited to that actor's next attempt (D17).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal
from uuid import UUID

from sqlalchemy.orm import Session

from app.core.algeria_geo import resolve_wilaya, verify_location
from app.models.address_identifier import AddressIdentifier
from app.models.audit_log import AuditLog
from app.models.enums import OrderStatus, QueueState, RiskDecision
from app.models.merchant import Merchant
from app.models.order import Order
from app.models.order_item import OrderItem
from app.models.phone_list_entry import PhoneListEntry
from app.models.product import Product
from app.models.shipment import Shipment
from app.repositories.address_identifier_repository import AddressIdentifierRepository
from app.schemas.order_edit import OrderEdit
from app.services.audit_service import AuditService
from app.services.confirmation_service import Actor
from app.services.identity_service import IdentityService
from app.services.webhook_service import WebhookService

EDITABLE_STATUSES = (OrderStatus.PENDING, OrderStatus.CONFIRMED)
# Shipment states in which nothing has reached a carrier yet. Every other state
# (accepted, picked_up, in_transit, ..., delivered, returned) means it was sent.
UNSENT_SHIPMENT_STATUSES = ("pending_dispatch", "cancelled", "dispatch_failed")
# Changes that make the stored risk assessment describe a different order (D15).
SCORING_FIELDS = frozenset({"phone", "wilaya", "commune", "address", "items"})
EDIT_ACTION = "order.updated"
# orders.total_amount is Numeric(12, 2).
MAX_TOTAL = Decimal("10000000000")


class OrderNotEditable(Exception):
    def __init__(self, reason: str, message: str):
        super().__init__(message)
        self.reason = reason
        self.message = message


class OrderEditInvalid(ValueError):
    """The edit itself is invalid (HTTP 422). ``field`` names the edited field it is about."""

    def __init__(self, message: str, field: str | None = None):
        super().__init__(message)
        self.field = field


@dataclass
class OrderEditResult:
    changes: dict[str, tuple] = field(default_factory=dict)
    total_delta: Decimal = Decimal("0")
    flags: list[str] = field(default_factory=list)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _line(item: OrderItem) -> dict:
    return {"id": str(item.id), "sku": item.sku, "product_name": item.product_name,
            "quantity": int(item.quantity), "unit_price": str(item.unit_price)}


def street_line(address: AddressIdentifier | None) -> str | None:
    """The street part of a stored address ("street,commune,wilaya" normalized)."""
    if address is None or not address.normalized_address:
        return None
    from app.services.order_service import OrderService
    suffix = "," + OrderService._normalize_address("", address.commune or "", address.wilaya or "")
    if address.normalized_address.endswith(suffix):
        return address.normalized_address[: -len(suffix)] or None
    return None


def upsell_owner(db: Session, order: Order) -> str | None:
    """Actor whose claimed edits produced the order's ``pending_upsell``."""
    rows = (
        db.query(AuditLog.metadata_json)
        .filter(AuditLog.action == EDIT_ACTION, AuditLog.resource_type == "order",
                AuditLog.resource_id == str(order.id), AuditLog.merchant_id == order.merchant_id)
        .order_by(AuditLog.created_at.desc())
        .limit(50)
        .all()
    )
    for (metadata,) in rows:
        if metadata and "upsell_actor_id" in metadata:
            return metadata["upsell_actor_id"]
    return None


def take_pending_upsell(db: Session, order: Order, actor: Actor | None) -> Decimal | None:
    """Clear ``pending_upsell`` and return it when ``actor`` earned it (D17).
    Another actor's next attempt discards it without attributing it."""
    pending = order.pending_upsell
    if pending is None:
        return None
    order.pending_upsell = None
    if actor is None or upsell_owner(db, order) != actor.id:
        return None
    return pending


class OrderEditService:
    def __init__(self, db: Session):
        self.db = db

    # ---- guards ---------------------------------------------------------
    def editable_shipment(self, order: Order) -> Shipment | None:
        """Raise OrderNotEditable, or return the (locked) unsent shipment to keep in sync."""
        if order.status not in EDITABLE_STATUSES:
            raise OrderNotEditable("status", f"An order that is {order.status.value} can no longer be edited")
        from app.services.shipping_service import ShippingService
        shipping = ShippingService(self.db)
        shipments = self.db.query(Shipment).filter(Shipment.order_id == order.id).all()
        if any(s.status not in UNSENT_SHIPMENT_STATUSES for s in shipments):
            raise OrderNotEditable("shipment_sent", "The shipment was already sent to the carrier")
        active = next((s for s in shipments if s.status == "pending_dispatch"), None)
        if active is None:
            return None
        # The dispatcher holds this lock while it talks to the carrier: wait, then re-check.
        active = shipping.lock(active)
        if active.status != "pending_dispatch":
            raise OrderNotEditable("shipment_sent", "The shipment was already sent to the carrier")
        return active

    # ---- edit -----------------------------------------------------------
    def apply(self, order: Order, edit: OrderEdit, actor: Actor, *, api_key_id: UUID | None = None,
              request_id: str | None = None, now: datetime | None = None) -> OrderEditResult:
        now = now or _utcnow()
        shipment = self.editable_shipment(order)
        result = OrderEditResult()
        changes = result.changes
        old_total = Decimal(order.total_amount)

        # Names.
        for name in ("first_name", "last_name"):
            value = getattr(edit, name)
            if value is not None and value != getattr(order, name):
                changes[name] = (getattr(order, name), value)
                setattr(order, name, value)

        # Phone: link to a get-or-created identifier, never rewrite the shared row.
        old_phone = order.phone_identifier.phone if order.phone_identifier else None
        if edit.phone is not None and edit.phone != old_phone:
            identity = IdentityService(self.db).resolve_customer(
                merchant_id=order.merchant_id, first_name=order.first_name,
                last_name=order.last_name, phone=edit.phone)
            order.phone_identifier = identity.phone_identifier
            order.customer_id = identity.customer.id
            changes["phone"] = (old_phone, edit.phone)

        self._edit_address(order, edit, changes)
        self._edit_delivery(order, edit, changes)
        items_changed = self._edit_items(order, edit, changes, old_total)

        # Total: explicit value wins; else items changed -> Σ lines + the unchanged delivery fee.
        new_total = old_total
        if edit.total_amount is not None:
            new_total = Decimal(edit.total_amount)
        elif items_changed:
            new_total = sum((i.line_total for i in order.items), Decimal("0")) + items_changed[1]
        if new_total <= 0:
            raise OrderEditInvalid("The order total must be greater than zero", field="total_amount")
        if new_total >= MAX_TOTAL:
            raise OrderEditInvalid("The order total is too large", field="total_amount")
        if new_total != old_total:
            changes["total_amount"] = (str(old_total), str(new_total))
            order.total_amount = new_total

        if not changes:
            return result
        result.total_delta = new_total - old_total
        if SCORING_FIELDS & changes.keys():
            order.edited_after_scoring = True

        upsell_actor = self._track_upsell(order, actor, result.total_delta, now)

        if "phone" in changes and self._phone_blocked(order.merchant_id, changes["phone"][1]):
            result.flags.append("phone_blocked")
        self.db.flush()
        if shipment is not None:
            self._sync_shipment(shipment, order, reallocate=bool(items_changed) or bool(
                {"wilaya", "commune", "address"} & changes.keys()))
        if "phone_blocked" in result.flags:
            self._force_review(order)

        metadata = {
            "actor_id": actor.id, "actor_name": actor.name,
            "changes": {key: list(value) for key, value in changes.items()},
            "total_delta": str(result.total_delta), "flags": result.flags,
        }
        if upsell_actor is not None:
            metadata["upsell_actor_id"] = upsell_actor
        AuditService(self.db).record(
            action=EDIT_ACTION, resource_type="order", resource_id=order.id,
            merchant_id=order.merchant_id, api_key_id=api_key_id, environment=order.environment,
            request_id=request_id, metadata=metadata,
        )
        WebhookService(self.db).enqueue(
            order.merchant_id, order.environment, EDIT_ACTION,
            {"order_id": str(order.id), "external_order_id": order.external_order_id,
             "environment": order.environment, "changed": sorted(changes),
             "order_status": order.status.value},
            store_id=order.store_id,
        )
        self.db.flush()
        return result

    # ---- parts ----------------------------------------------------------
    def _edit_address(self, order: Order, edit: OrderEdit, changes: dict) -> None:
        if edit.wilaya is None and edit.commune is None and edit.address is None:
            return
        from app.services.order_service import OrderService
        current = order.address_identifier
        wilaya = edit.wilaya if edit.wilaya is not None else (current.wilaya if current else None)
        commune = edit.commune if edit.commune is not None else (current.commune if current else None)
        if not wilaya or not commune:
            raise OrderEditInvalid("wilaya and commune are required", field="commune")
        if edit.wilaya is not None or edit.commune is not None:
            if resolve_wilaya(wilaya) is None:
                raise OrderEditInvalid("Unknown wilaya", field="wilaya")
            if verify_location(wilaya, commune)["level"] != "full":
                raise OrderEditInvalid("This commune is not in the selected wilaya", field="commune")
        street = edit.address
        if street is None:
            # The stored line is "street,commune,wilaya" normalized: take the street back.
            street = street_line(current)
        if not street:
            raise OrderEditInvalid("address is required when changing the wilaya or commune", field="address")
        typed = None
        if edit.address is not None:
            typed = edit.address.strip()[:500]
            if not typed:
                raise OrderEditInvalid("address cannot be empty", field="address")
        normalized = OrderService._normalize_address(street, commune, wilaya)
        address_hash = OrderService._hash_address(normalized)
        if current is not None and current.address_hash == address_hash:
            if typed is not None and typed != order.address_text:
                # Same identity (case/punctuation only): keep the text and leave a trace.
                changes["address"] = (order.address_text or street_line(current), typed)
                order.address_text = typed
            return
        repository = AddressIdentifierRepository(self.db)
        target = repository.get_by_hash(address_hash)
        if target is None:
            target = repository.create(AddressIdentifier(
                normalized_address=normalized, wilaya=wilaya, commune=commune, address_hash=address_hash))
        old = {"wilaya": current.wilaya if current else None, "commune": current.commune if current else None,
               "address": current.normalized_address if current else None}
        new = {"wilaya": target.wilaya, "commune": target.commune, "address": target.normalized_address}
        if typed is not None:
            old["address"], new["address"] = order.address_text or old["address"], typed
            order.address_text = typed
        for key in ("wilaya", "commune", "address"):
            if old[key] != new[key]:
                changes[key] = (old[key], new[key])
        order.address_identifier = target

    def _edit_delivery(self, order: Order, edit: OrderEdit, changes: dict) -> None:
        if not {"delivery_type", "stop_desk_id"} & edit.model_fields_set:
            return  # delivery untouched (older stop-desk orders may lack a stop_desk_id)
        delivery_type = edit.delivery_type or order.delivery_type or "home"
        stop_desk_id = order.stop_desk_id
        if "stop_desk_id" in edit.model_fields_set:
            stop_desk_id = edit.stop_desk_id or None
        if delivery_type == "home":
            stop_desk_id = None
        elif not stop_desk_id:
            raise OrderEditInvalid("stop_desk_id is required for stop desk delivery", field="stop_desk_id")
        if delivery_type != order.delivery_type:
            changes["delivery_type"] = (order.delivery_type, delivery_type)
            order.delivery_type = delivery_type
        if stop_desk_id != order.stop_desk_id:
            changes["stop_desk_id"] = (order.stop_desk_id, stop_desk_id)
            order.stop_desk_id = stop_desk_id

    def _edit_items(self, order: Order, edit: OrderEdit, changes: dict, old_total: Decimal):
        """Returns False, or (True, delivery_fee) when the lines changed."""
        if not edit.items:
            return False
        before = [_line(i) for i in order.items]
        # No lines: nothing tells the fee apart from the goods, so it counts as 0.
        fee = old_total - sum((i.line_total for i in order.items), Decimal("0")) if order.items else Decimal("0")
        lines = {item.id: item for item in order.items}
        for change in edit.items:
            if change.id is not None:
                line = lines.get(change.id)
                if line is None:
                    raise OrderEditInvalid("Unknown order line", field="items")
                if change.remove:
                    order.items.remove(line)
                    del lines[change.id]
                    continue
                if change.quantity is not None:
                    line.quantity = change.quantity
                if change.unit_price is not None:
                    line.unit_price = change.unit_price
                continue
            product = self.db.get(Product, change.product_id)
            if product is None or product.store_id != order.store_id or product.merchant_id != order.merchant_id:
                raise OrderEditInvalid("Product not found in this store's catalogue", field="items")
            if change.unit_price is None:
                raise OrderEditInvalid("unit_price is required for an added product", field="items")
            order.items.append(OrderItem(
                product_name=product.name, sku=product.sku, product_category=None,
                product_category_normalized=product.category,
                quantity=change.quantity or 1, unit_price=change.unit_price,
            ))
        if not order.items:
            raise OrderEditInvalid("An order needs at least one product line", field="items")
        self.db.flush()
        after = [_line(i) for i in order.items]
        if after == before:
            return False
        changes["items"] = (before, after)
        return True, fee

    def _track_upsell(self, order: Order, actor: Actor, delta: Decimal, now: datetime) -> str | None:
        """D17: only the claim holder's edits count; returns the upsell owner to record."""
        from app.services import confirmation_queue_service as queue
        if not (queue.claim_is_active(order, now) and order.claimed_by == actor.id):
            return None
        order.claimed_until = now + queue.CLAIM_TTL  # every save renews the claim (D12)
        pending = order.pending_upsell or Decimal("0")
        if pending and upsell_owner(self.db, order) != actor.id:
            pending = Decimal("0")  # an earlier holder's upsell is not this actor's
        pending += delta
        order.pending_upsell = pending if pending > 0 else None
        return actor.id if order.pending_upsell is not None else None

    def _phone_blocked(self, merchant_id: UUID, phone: str) -> bool:
        return self.db.query(PhoneListEntry.id).filter(
            PhoneListEntry.merchant_id == merchant_id, PhoneListEntry.phone == phone,
            PhoneListEntry.list_type == "block",
        ).first() is not None

    def _force_review(self, order: Order) -> None:
        """Blocked phone: back to the confirmation queue now and the shipment held for review."""
        if order.status == OrderStatus.PENDING:
            order.queue_state = QueueState.OPEN.value
            order.callback_at = None
        from app.services.shipping_service import ShippingService
        with self.db.begin_nested():
            ShippingService(self.db).on_escalation(order, self.db.get(Merchant, order.merchant_id),
                                                   RiskDecision.REVIEW)

    def _sync_shipment(self, shipment: Shipment, order: Order, reallocate: bool) -> None:
        """Keep an unsent shipment consistent with the edited order."""
        from app.services.shipping_service import STOCK_HOLDS, ShippingService
        shipping = ShippingService(self.db)
        shipment.cod_amount = order.total_amount
        shipment.delivery_type = order.delivery_type or "home"
        if reallocate:
            stock = (shipment.meta or {}).get("stock")
            if stock == "reserved":
                shipping.inventory.release(shipment)
                shipment.allocations = []
                shipping.allocate_and_reserve(shipment)
            elif shipment.hold_reason in STOCK_HOLDS:
                shipping.allocate_and_reserve(shipment)
        self.db.flush()
