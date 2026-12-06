"""Creates and holds shipments from risk decisions and customer confirmations.

Invariant: a shipment held for ``review`` / ``rejected`` is never dispatchable
(no ``next_attempt_at``) until a merchant explicitly approves it.
"""
import logging
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

from sqlalchemy import and_, func, literal, not_, or_
from sqlalchemy.orm import Session

from app.core.algeria_geo import resolve_wilaya
from app.models.carrier_account import CarrierAccount
from app.models.carrier_warehouse import CarrierWarehouse
from app.models.enums import OrderStatus, RiskDecision
from app.models.merchant import Merchant
from app.services.notification_service import notify
from app.models.order import Order
from app.models.product import Product
from app.models.risk_assessment import RiskAssessment
from app.models.shipment import Shipment
from app.models.shipping_settings import ShippingSettings
from app.services.audit_service import AuditService
from app.services.carrier_account_service import CarrierAccountService
from app.services.carriers.base import CarrierError
from app.services.inventory_service import AlreadyAllocated, InsufficientStock, InventoryService
from app.services.outcome_service import OutcomeExists, record_outcome
from app.services.shipping_settings_service import ShippingSettingsService

logger = logging.getLogger(__name__)

INACTIVE_STATUSES = ("cancelled", "returned", "delivered", "dispatch_failed")
RISK_HOLDS = ("review", "rejected")
STOCK_HOLDS = ("out_of_stock", "unmapped_product", "mixed_source")
CLOSED_ORDER_STATUSES = (OrderStatus.CANCELLED, OrderStatus.RETURNED, OrderStatus.DELIVERED)
DEFAULT_DISPATCH_TRIGGER = "after_confirmation"
DEFAULT_CONFIRMATION_TIMEOUT_HOURS = 24


class ShipmentActionRefused(ValueError):
    """The requested action is not valid for the shipment's current state."""


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)


def _now() -> datetime:
    return datetime.now(timezone.utc)


class ShippingService:
    def __init__(self, db: Session):
        self.db = db
        self.settings_service = ShippingSettingsService(db)
        self.inventory = InventoryService(db)
        self._quiet = False  # suppress hold notifications while re-allocating at dispatch time

    # ---- helpers ------------------------------------------------------
    def active_shipment(self, order_id: UUID) -> Shipment | None:
        return self.db.query(Shipment).filter(
            Shipment.order_id == order_id, Shipment.status.notin_(INACTIVE_STATUSES)
        ).first()

    def lock(self, shipment: Shipment) -> Shipment:
        """Row-lock the shipment and reload it, so a concurrent dispatch/cancel is seen.
        Pending in-memory changes are flushed first so the reload keeps them."""
        self.db.flush()
        locked = self.db.query(Shipment).filter(Shipment.id == shipment.id).with_for_update().populate_existing().first()
        return locked if locked is not None else shipment

    @staticmethod
    def confirmation_applies(merchant: Merchant | None) -> bool:
        if merchant is None or not merchant.whatsapp_confirmation_enabled:
            return False
        return "allow" in (merchant.whatsapp_confirmation_decisions or "").split(",")

    def _due(self, store_id: UUID | None, now: datetime | None = None) -> datetime:
        minutes = self.settings_service.get_or_default(store_id).hold_minutes if store_id else 15
        return (now or _now()) + timedelta(minutes=minutes)

    def _hold(self, shipment: Shipment, reason: str) -> None:
        shipment.hold_reason = reason
        shipment.next_attempt_at = None

    @staticmethod
    def _set_meta(shipment: Shipment, **values) -> None:
        meta = {**(shipment.meta or {}), **values}
        shipment.meta = {k: v for k, v in meta.items() if v is not None}

    def _release_stock_hold(self, shipment: Shipment) -> None:
        """The only way to clear a stock hold: never makes an unconfirmed order due.
        A customer who timed out while the stock hold lasted lands on ``no_answer``."""
        meta = shipment.meta or {}
        if meta.get("needs_confirmation"):
            self._hold(shipment, "no_answer" if meta.get("no_answer") else "awaiting_confirmation")
        else:
            self._set_meta(shipment, no_answer=None)
            self._release_hold(shipment)

    def _release_hold(self, shipment: Shipment, now: datetime | None = None) -> None:
        shipment.hold_reason = None
        shipment.next_attempt_at = self._due(shipment.store_id, now)

    def _notify(self, shipment: Shipment, kind: str, title: str, message: str, severity: str = "warning") -> None:
        notify(self.db, merchant_id=shipment.merchant_id, store_id=shipment.store_id, environment=shipment.environment,
               kind=kind, severity=severity, title=title, message=message,
               resource_type="shipment", resource_id=shipment.id,
               metadata={"shipment_id": str(shipment.id), "order_id": str(shipment.order_id),
                         "status": shipment.status, "hold_reason": shipment.hold_reason,
                         "tracking_number": shipment.tracking_number})

    def _notify_hold(self, shipment: Shipment) -> None:
        if shipment.store_id is None or shipment.hold_reason is None:
            return
        if self.settings_service.get_or_default(shipment.store_id).notify_on_hold:
            self._notify(shipment, "shipment.held", "Shipment on hold",
                         f"A shipment is on hold: {shipment.hold_reason}.")

    def _audit(self, shipment: Shipment, action: str, actor_key, extra: dict | None = None) -> None:
        AuditService(self.db).record(
            action=f"shipment.{action}", resource_type="shipment", resource_id=shipment.id,
            merchant_id=shipment.merchant_id, environment=shipment.environment,
            metadata={"actor": str(actor_key) if actor_key is not None else None,
                      "order_id": str(shipment.order_id), **(extra or {})},
        )

    # ---- creation -----------------------------------------------------
    def on_decision(self, order: Order, merchant: Merchant | None, decision: RiskDecision,
                    notify: bool = True) -> Shipment | None:
        from app.services.entitlements import shipping_allowed
        if not shipping_allowed(merchant if merchant is not None else self.db.get(Merchant, order.merchant_id),
                                getattr(order, "environment", None)):
            return None  # the plan has no shipping: no shipment, no shipping queue
        settings = None
        needs_decision = decision in (RiskDecision.REVIEW, RiskDecision.REJECT)
        if order.store_id is not None:
            settings = self.settings_service.get_or_default(order.store_id)
        # A risk hold is the merchant's decision queue: it must exist whether or not a carrier is
        # linked yet (and for orders placed before the link). Only automatic dispatch needs a carrier.
        if not needs_decision:
            if order.store_id is None:
                has_account = self.db.query(CarrierAccount.id).filter(
                    CarrierAccount.merchant_id == order.merchant_id,
                    CarrierAccount.environment == order.environment).first()
                if has_account is None:
                    return None
            else:
                first = CarrierAccountService(self.db).first_linked_at(order.store_id, order.environment)
                if first is None or _aware(order.created_at) < _aware(first):
                    return None
        existing = self.active_shipment(order.id)
        if existing is not None:
            return existing

        now = _now()
        shipment_id = uuid4()
        shipment = Shipment(
            id=shipment_id, merchant_id=order.merchant_id, store_id=order.store_id, order_id=order.id,
            environment=order.environment, status="pending_dispatch", idempotency_key=str(shipment_id),
            cod_amount=order.total_amount, delivery_type=order.delivery_type or "home",
            allocations=[], meta={}, hold_reason=None, next_attempt_at=None,
        )
        reserve = False
        if decision is RiskDecision.REVIEW:
            shipment.hold_reason = "review"
        elif decision is RiskDecision.REJECT:
            shipment.hold_reason = "rejected"
        elif settings is None:
            shipment.hold_reason = "no_store"
        elif self.confirmation_applies(merchant) and settings.dispatch_trigger == "after_confirmation":
            shipment.hold_reason = "awaiting_confirmation"
            reserve = settings.reserve_on_accept
        else:
            shipment.next_attempt_at = now + timedelta(minutes=settings.hold_minutes)
            reserve = settings.reserve_on_accept
        if shipment.hold_reason == "awaiting_confirmation":
            shipment.meta = {"needs_confirmation": True}
        self.db.add(shipment)
        self.db.flush()
        if notify and (shipment.hold_reason in RISK_HOLDS or shipment.hold_reason == "no_store"):
            self._notify_hold(shipment)
        if reserve:
            self.allocate_and_reserve(shipment)
        return shipment

    def on_escalation(self, order: Order, merchant: Merchant | None, decision: RiskDecision) -> Shipment | None:
        """A later order raised this order's risk decision to review/reject: put its
        shipment in the merchant's decision queue if it has not left yet."""
        if decision not in (RiskDecision.REVIEW, RiskDecision.REJECT):
            return None
        shipment = self.active_shipment(order.id)
        if shipment is None:
            # Never bring back a shipment the merchant cancelled or archived.
            if self.db.query(Shipment.id).filter(Shipment.order_id == order.id).first() is not None:
                return None
            return self.on_decision(order, merchant, decision)
        # The dispatcher holds this row lock while it talks to the carrier. Waiting for it
        # would stall order intake behind a carrier call; a shipment being sent is past holding.
        self.db.flush()
        shipment = self.db.query(Shipment).filter(Shipment.id == shipment.id).with_for_update(
            skip_locked=True).populate_existing().first()
        if shipment is None:
            return None
        # Already with the carrier, or the merchant already decided: only the score changes.
        if shipment.status != "pending_dispatch" or (shipment.meta or {}).get("merchant_approved"):
            return shipment
        reason = "rejected" if decision is RiskDecision.REJECT else "review"
        if shipment.hold_reason != reason:
            # Like a shipment created on hold: nothing stays reserved until the merchant approves.
            self.inventory.release(shipment)
            self._hold(shipment, reason)
            self._notify_hold(shipment)
            self.db.flush()
        return shipment

    def backfill_decision_holds(self, merchant_id: UUID, environment: str, store_id: UUID | None = None,
                                limit: int = 200) -> int:
        """Give every open order whose latest risk decision is review/reject, and that has no
        shipment at all, its held shipment, so it appears in the pending-decision queue (orders
        created before a carrier was linked, or whose shipping hook failed)."""
        has_shipment = self.db.query(Shipment.id).filter(Shipment.order_id == Order.id).exists()
        query = self.db.query(Order).filter(
            Order.merchant_id == merchant_id, Order.environment == environment,
            Order.status.notin_(CLOSED_ORDER_STATUSES), ~has_shipment,
            self.db.query(RiskAssessment.id).filter(
                RiskAssessment.order_id == Order.id,
                RiskAssessment.decision.in_((RiskDecision.REVIEW, RiskDecision.REJECT))).exists())
        if store_id is not None:
            query = query.filter(Order.store_id == store_id)
        created = 0
        merchant = self.db.get(Merchant, merchant_id)
        for order in query.order_by(Order.created_at.desc()).limit(limit).all():
            latest = self.db.query(RiskAssessment).filter(RiskAssessment.order_id == order.id).order_by(
                RiskAssessment.created_at.desc(), RiskAssessment.id.desc()).first()
            if latest is None or latest.decision not in (RiskDecision.REVIEW, RiskDecision.REJECT):
                continue
            with self.db.begin_nested():
                if self.on_decision(order, merchant, latest.decision, notify=False) is not None:
                    created += 1
        return created

    # ---- allocation ---------------------------------------------------
    def _wilaya_code(self, order: Order) -> str | None:
        address = order.address_identifier
        return resolve_wilaya(address.wilaya) if address is not None else None

    def _stock_hold(self, shipment: Shipment, reason: str, backorder: bool = False) -> None:
        if shipment.hold_reason in RISK_HOLDS:
            return  # a risk hold is never replaced by a weaker one
        previous = shipment.hold_reason
        self._hold(shipment, reason)
        if backorder:
            shipment.meta = {**(shipment.meta or {}), "backorder": True}
        if previous != reason and not self._quiet:
            self._notify_hold(shipment)

    def _candidate_warehouses(self, account: CarrierAccount, wilaya: str | None) -> list[CarrierWarehouse]:
        rows = self.db.query(CarrierWarehouse).filter(
            CarrierWarehouse.carrier_account_id == account.id, CarrierWarehouse.is_active.is_(True)).all()
        return sorted(rows, key=lambda w: (0 if wilaya and w.wilaya_code == wilaya else 1, w.name))

    def _find_warehouse(self, account: CarrierAccount, wilaya, needs: dict) -> CarrierWarehouse | None:
        for warehouse in self._candidate_warehouses(account, wilaya):
            if all(self.inventory.available(product.id, warehouse.id) >= qty for product, qty in needs.values()):
                return warehouse
        return None

    def allocate_and_reserve(self, shipment: Shipment, account: CarrierAccount | None = None) -> None:
        """Reserve stock. With ``account`` only that carrier's warehouses are considered (no fallback)."""
        if (shipment.meta or {}).get("stock") == "reserved":
            return
        if (shipment.meta or {}).get("ship_unlinked"):
            return  # the merchant chose to ship without linking: never re-hold it as unmapped
        order = self.db.get(Order, shipment.order_id)
        if order is None or not order.items:
            return
        matched, unmatched = self.inventory.match_items(order.store_id, list(order.items))
        if unmatched and not matched and not self.inventory.store_has_products(order.store_id):
            # The merchant does not use Ordium's inventory for this store: every product
            # is "unlinked", and holding them would stop all automatic shipping. Ship from
            # the merchant's own location without stock tracking, as approve_unlinked does.
            self._ship_untracked(shipment, order)
            return
        if unmatched:
            self._stock_hold(shipment, "unmapped_product")
            return
        fulfillments = {product.fulfillment for _, product in matched}
        if len(fulfillments) > 1:
            self._stock_hold(shipment, "mixed_source")
            return
        needs: dict = {}
        for item, product in matched:
            current = needs.get(product.id, (product, 0))
            needs[product.id] = (product, current[1] + int(item.quantity))

        settings = self.settings_service.get_or_default(order.store_id)
        if account is not None:
            primary, fallback = account, None
        else:
            primary, fallback = self.settings_service.resolve_route(
                order.store_id, order.environment, self._wilaya_code(order))
        if primary is not None:
            shipment.carrier_account_id = primary.id

        if fulfillments == {"merchant"}:
            shipment.fulfillment, shipment.warehouse_id = "merchant", None
            # Merchant-location stock is tracked only where a StockLevel row exists for it,
            # and never for TEST shipments (TEST must not touch the merchant's real stock).
            tracked = {} if shipment.environment == "test" else {
                pid: need for pid, need in needs.items() if self.inventory.is_tracked(pid, None)}
            if not tracked:
                shipment.allocations = []
                self.inventory._set_state(shipment, "untracked")
                self._clear_stock_hold_if_reserved(shipment)
                return
            if all(self.inventory.available(p.id, None) >= q for p, q in tracked.values()):
                self._reserve(shipment, tracked, None)
                self._clear_stock_hold_if_reserved(shipment)
                return
            self._out_of_stock(shipment, settings, None)
            return

        shipment.fulfillment = "carrier"
        wilaya = self._wilaya_code(order)
        warehouse = self._find_warehouse(primary, wilaya, needs) if primary is not None else None
        chosen = primary
        if warehouse is None and settings.out_of_stock_policy == "other_warehouse" and fallback is not None:
            warehouse = self._find_warehouse(fallback, wilaya, needs)
            chosen = fallback
            if warehouse is not None:
                shipment.meta = {**(shipment.meta or {}), "fell_back": True}
        if warehouse is None:
            self._out_of_stock(shipment, settings, primary)
            return
        shipment.carrier_account_id, shipment.warehouse_id = chosen.id, warehouse.id
        self._reserve(shipment, needs, warehouse.id)
        self._clear_stock_hold_if_reserved(shipment)

    def _ship_untracked(self, shipment: Shipment, order: Order) -> None:
        primary, _fallback = self.settings_service.resolve_route(
            order.store_id, order.environment, self._wilaya_code(order))
        if primary is not None:
            shipment.carrier_account_id = primary.id
        shipment.fulfillment, shipment.warehouse_id, shipment.allocations = "merchant", None, []
        self.inventory._set_state(shipment, "untracked")
        if shipment.hold_reason == "unmapped_product":
            self._release_stock_hold(shipment)

    def _clear_stock_hold_if_reserved(self, shipment: Shipment) -> None:
        if (shipment.meta or {}).get("stock") in ("reserved", "untracked") and shipment.hold_reason in STOCK_HOLDS:
            self._release_stock_hold(shipment)

    def _reserve(self, shipment: Shipment, needs: dict, warehouse_id) -> None:
        try:
            self.inventory.reserve(shipment, [(p, warehouse_id, q) for p, q in needs.values()])
        except AlreadyAllocated:
            return
        except InsufficientStock:
            self._stock_hold(shipment, "out_of_stock")

    def _out_of_stock(self, shipment: Shipment, settings, primary) -> None:
        shipment.warehouse_id = None
        self._stock_hold(shipment, "out_of_stock", backorder=settings.out_of_stock_policy == "backorder")

    def release_backorders(self, product_ids: set) -> int:
        """Stock arrived: retry allocation of backordered shipments that need these products."""
        store_ids = {sid for (sid,) in self.db.query(Product.store_id).filter(Product.id.in_(product_ids)).all()}
        if not store_ids:
            return 0
        rows = self.db.query(Shipment).filter(
            Shipment.status == "pending_dispatch", Shipment.hold_reason == "out_of_stock",
            Shipment.store_id.in_(store_ids)).order_by(
            Shipment.created_at.asc()).all()
        released = 0
        for shipment in rows:
            if not (shipment.meta or {}).get("backorder"):
                continue
            order = self.db.get(Order, shipment.order_id)
            if order is None or order.store_id is None:
                continue
            matched, _ = self.inventory.match_items(order.store_id, list(order.items))
            if not any(product.id in product_ids for _, product in matched):
                continue
            if self.close_if_order_closed(shipment, order):
                continue
            self.allocate_and_reserve(shipment)
            if shipment.hold_reason != "out_of_stock":
                released += 1
        if released:
            self.db.flush()
        return released

    def reevaluate_store_holds(self, store_id: UUID, environment: str | None = None) -> int:
        """The cause of a stock hold may be fixed (product created, fulfillment changed, carrier
        link added): re-run allocation for the store's unmapped / mixed-source holds and for
        backordered out-of-stock holds (a plain ``hold`` policy waits for the merchant).
        Returns the number of shipments whose hold changed."""
        query = self.db.query(Shipment.id).filter(
            Shipment.store_id == store_id, Shipment.status == "pending_dispatch",
            Shipment.hold_reason.in_(STOCK_HOLDS))
        if environment is not None:
            query = query.filter(Shipment.environment == environment)
        changed = 0
        for (shipment_id,) in query.order_by(Shipment.created_at.asc()).all():
            shipment = self.db.get(Shipment, shipment_id)
            if shipment is None:
                continue
            shipment = self.lock(shipment)
            before = shipment.hold_reason
            if shipment.status != "pending_dispatch" or before not in STOCK_HOLDS:
                continue
            if before == "out_of_stock" and not (shipment.meta or {}).get("backorder"):
                continue
            order = self.db.get(Order, shipment.order_id)
            if order is None:
                continue
            if self.close_if_order_closed(shipment, order):
                changed += 1
                continue
            self.allocate_and_reserve(shipment)
            if shipment.hold_reason != before:
                changed += 1
        self.db.flush()
        return changed

    def stores_with_stock_holds(self) -> list[tuple[UUID, str]]:
        """(store_id, environment) pairs that have re-evaluable stock holds (periodic pass)."""
        return [(sid, env) for sid, env in self.db.query(Shipment.store_id, Shipment.environment).filter(
            Shipment.status == "pending_dispatch", Shipment.hold_reason.in_(STOCK_HOLDS),
            Shipment.store_id.is_not(None)).distinct().all()]

    def close_if_order_closed(self, shipment: Shipment, order: Order | None) -> bool:
        """An order that is already cancelled / returned / delivered never ships: cancel the
        pending shipment and release its stock. Returns True when the shipment was closed."""
        if order is None or order.status not in CLOSED_ORDER_STATUSES or shipment.status != "pending_dispatch":
            return False
        self._cancel(shipment)
        self._set_meta(shipment, closed_order_status=order.status.value)
        self.db.flush()
        return True

    # ---- confirmation -------------------------------------------------
    def on_confirmed(self, order: Order) -> Shipment | None:
        shipment = self.active_shipment(order.id)
        if shipment is None or shipment.status != "pending_dispatch":
            return shipment
        self._set_meta(shipment, needs_confirmation=None, no_answer=None)
        if shipment.hold_reason in ("awaiting_confirmation", "no_answer"):
            self._release_hold(shipment)
        self.db.flush()
        return shipment

    def on_cancelled(self, order: Order) -> Shipment | None:
        self.db.flush()
        shipment = self.active_shipment(order.id)
        if shipment is None:
            return None
        shipment = self.lock(shipment)
        if shipment.status in INACTIVE_STATUSES:
            return shipment
        return self._cancel_shipment(shipment)

    def cancel_shipment(self, shipment: Shipment, actor_key) -> Shipment:
        """Merchant-initiated cancel of one shipment (before pickup only)."""
        shipment = self.lock(shipment)
        if shipment.status not in ("pending_dispatch", "accepted"):
            raise ShipmentActionRefused(f"Shipment is {shipment.status}")
        self._cancel_shipment(shipment)
        if shipment.status == "cancelled":
            self._audit(shipment, "cancel", actor_key)
            self.db.flush()
        return shipment

    def _cancel_shipment(self, shipment: Shipment) -> Shipment:
        if shipment.status == "pending_dispatch":
            self._cancel(shipment)
        elif shipment.status == "accepted":
            account = self.db.get(CarrierAccount, shipment.carrier_account_id) if shipment.carrier_account_id else None
            adapter = CarrierAccountService(self.db).adapter_for(account) if account is not None else None
            if adapter is not None and adapter.capabilities.cancel and shipment.tracking_number:
                try:
                    adapter.cancel_shipment(shipment.tracking_number)
                except CarrierError as exc:
                    shipment.last_error = str(exc)[:500]
                    self._notify(shipment, "shipment.cancel_failed", "Shipment cancellation failed",
                                 "The carrier refused to cancel the shipment; cancel it manually.")
                    self.db.flush()
                    return shipment
                except Exception:
                    logger.exception("unexpected error cancelling shipment %s at the carrier", shipment.id)
                    shipment.last_error = "unexpected carrier cancel error"
                    self._notify(shipment, "shipment.cancel_failed", "Shipment cancellation failed",
                                 "The carrier refused to cancel the shipment; cancel it manually.")
                    self.db.flush()
                    return shipment
            else:
                self._notify(shipment, "shipment.cancel_at_carrier_manually", "Cancel the shipment at the carrier",
                             "The order was cancelled but the carrier cannot cancel automatically; cancel it manually.")
            self._cancel(shipment)
        else:
            self._notify(shipment, "shipment.cancel_after_pickup", "Order cancelled after pickup",
                         "The order was cancelled after the carrier picked up the parcel.")
        self.db.flush()
        return shipment

    def _cancel(self, shipment: Shipment) -> None:
        shipment.status = "cancelled"
        shipment.next_attempt_at = None
        self.inventory.release(shipment)

    def _confirmation_off(self):
        """SQL: the store no longer waits for confirmation (trigger on_allow, or the merchant's
        WhatsApp confirmation is off / does not cover ALLOW)."""
        decisions = literal(",") + func.coalesce(Merchant.whatsapp_confirmation_decisions, "") + literal(",")
        confirms = and_(Merchant.whatsapp_confirmation_enabled.is_(True), decisions.like("%,allow,%"))
        trigger = func.coalesce(ShippingSettings.dispatch_trigger, DEFAULT_DISPATCH_TRIGGER)
        return or_(trigger == "on_allow", not_(confirms))

    def _expiry_candidates(self, *criteria):
        return self.db.query(Shipment).join(Merchant, Merchant.id == Shipment.merchant_id).outerjoin(
            ShippingSettings, ShippingSettings.store_id == Shipment.store_id).filter(
            Shipment.status == "pending_dispatch", Shipment.store_id.is_not(None), *criteria)

    def expire_unconfirmed(self, now: datetime | None = None) -> int:
        """Confirmation timeouts and confirmation-setting changes. Only rows that can change
        are selected in SQL: needs-confirmation rows of stores that stopped waiting, and
        awaiting / stock-held rows older than their store's timeout."""
        now = now or _now()
        needs = Shipment.meta["needs_confirmation"].as_boolean().is_(True)
        no_answer_flag = func.coalesce(Shipment.meta["no_answer"].as_boolean(), False).is_(False)
        changed = 0
        released = self._expiry_candidates(
            needs, Shipment.hold_reason.in_(("awaiting_confirmation", "no_answer") + STOCK_HOLDS),
            self._confirmation_off()).all()
        for shipment in released:
            self._set_meta(shipment, needs_confirmation=None, no_answer=None)
            if shipment.hold_reason in ("awaiting_confirmation", "no_answer"):
                self._release_hold(shipment, now)
            changed += 1
        timeout = func.coalesce(ShippingSettings.confirmation_timeout_hours, DEFAULT_CONFIRMATION_TIMEOUT_HOURS)
        hours = {h for (h,) in self.db.query(ShippingSettings.confirmation_timeout_hours).distinct()}
        hours.add(DEFAULT_CONFIRMATION_TIMEOUT_HOURS)
        overdue = or_(*[and_(timeout == h, Shipment.created_at <= now - timedelta(hours=h)) for h in sorted(hours)])
        waiting = and_(needs, no_answer_flag, Shipment.hold_reason.in_(("awaiting_confirmation",) + STOCK_HOLDS))
        released_ids = {s.id for s in released}
        for shipment in self._expiry_candidates(waiting, overdue, not_(self._confirmation_off())).all():
            if shipment.id in released_ids:
                continue
            if shipment.hold_reason == "awaiting_confirmation":
                self._hold(shipment, "no_answer")
            else:
                self._set_meta(shipment, no_answer=True)
            changed += 1
        if changed:
            self.db.flush()
        return changed

    # ---- merchant actions --------------------------------------------
    def _require_pending(self, shipment: Shipment) -> None:
        self.lock(shipment)  # same instance, reloaded under a row lock
        if shipment.status != "pending_dispatch":
            raise ShipmentActionRefused(f"Shipment is {shipment.status}")

    def _open_for_dispatch(self, shipment: Shipment, action: str, actor_key) -> Shipment:
        order = self.db.get(Order, shipment.order_id)
        if order is not None and order.status in CLOSED_ORDER_STATUSES:
            raise ShipmentActionRefused(f"Order is {order.status.value}")
        self._set_meta(shipment, needs_confirmation=None, no_answer=None,
                       merchant_approved={"by": str(actor_key) if actor_key is not None else None,
                                          "at": _now().isoformat()})
        # "Accept and send" is the merchant's own decision: send on the next dispatcher
        # run. The configured hold delay is a window to cancel automatic sends, not this one.
        self._release_hold(shipment)
        shipment.next_attempt_at = _now()
        self._audit(shipment, action, actor_key)
        self.db.flush()
        if shipment.store_id is not None and self.settings_service.get_or_default(shipment.store_id).reserve_on_accept:
            self.allocate_and_reserve(shipment)
        return shipment

    def approve(self, shipment: Shipment, actor_key) -> Shipment:
        self._require_pending(shipment)
        if shipment.hold_reason == "unmapped_product":
            return self.approve_unlinked(shipment, actor_key)
        if shipment.hold_reason not in RISK_HOLDS + ("no_answer",):
            raise ShipmentActionRefused("Shipment is not held for review")
        return self._open_for_dispatch(shipment, "approve", actor_key)

    def approve_unlinked(self, shipment: Shipment, actor_key) -> Shipment:
        """Ship an order whose products are not linked to inventory, from the merchant's own
        location and without stock tracking (no reservation, no carrier-warehouse stock).
        Linking the product instead keeps stock counts exact; this is the merchant's choice."""
        self._require_pending(shipment)
        if shipment.hold_reason != "unmapped_product":
            raise ShipmentActionRefused("Shipment is not held for an unlinked product")
        shipment.fulfillment = "merchant"
        shipment.warehouse_id = None
        shipment.allocations = []
        shipment.meta = {**(shipment.meta or {}), "stock": "untracked", "ship_unlinked": True}
        return self._open_for_dispatch(shipment, "approve_unlinked", actor_key)

    REJECT_REASONS = {
        "review": "risk_decision", "rejected": "risk_decision", "no_answer": "unreachable",
        "unmapped_product": "other", "mixed_source": "other", "no_store": "other",
        "out_of_stock": "out_of_stock",
    }

    def reject(self, shipment: Shipment, actor_key) -> Shipment:
        self._require_pending(shipment)
        reason = self.REJECT_REASONS.get(shipment.hold_reason)
        if reason is None:
            raise ShipmentActionRefused("Shipment cannot be rejected in its current state")
        self._cancel(shipment)
        recorded = True
        order = self.db.get(Order, shipment.order_id)
        if order is not None:
            try:
                record_outcome(self.db, order, "cancelled", source="merchant", reason=reason)
            except OutcomeExists:
                recorded = False
        self._audit(shipment, "reject", actor_key, {"outcome_recorded": recorded, "reason": reason})
        self.db.flush()
        return shipment

    def restore(self, shipment: Shipment, actor_key) -> Shipment:
        self._require_pending(shipment)
        order = self.db.get(Order, shipment.order_id)
        if shipment.hold_reason != "rejected" or (order is not None and order.status == OrderStatus.CANCELLED):
            raise ShipmentActionRefused("Only a rejected, uncancelled order can be restored")
        return self._open_for_dispatch(shipment, "restore", actor_key)

    def archive(self, shipment: Shipment, actor_key) -> Shipment:
        self._require_pending(shipment)
        self._cancel(shipment)
        shipment.meta = {**(shipment.meta or {}), "archived": True}
        self._audit(shipment, "archive", actor_key)
        self.db.flush()
        return shipment

    def dispatch_from(self, shipment: Shipment, warehouse_id: UUID, actor_key) -> Shipment:
        self._require_pending(shipment)
        if shipment.hold_reason in RISK_HOLDS:
            raise ShipmentActionRefused("Approve the order before dispatching it")
        order = self.db.get(Order, shipment.order_id)
        warehouse = self.db.get(CarrierWarehouse, warehouse_id)
        if order is None or warehouse is None or order.store_id is None:
            raise ShipmentActionRefused("Warehouse not found")
        primary, fallback = self.settings_service.resolve_route(
            order.store_id, order.environment, self._wilaya_code(order))
        allowed = {a.id for a in (primary, fallback) if a is not None}
        if warehouse.carrier_account_id not in allowed:
            raise ShipmentActionRefused("Warehouse does not belong to this order's carrier route")
        matched, unmatched = self.inventory.match_items(order.store_id, list(order.items))
        if unmatched or any(p.fulfillment != "carrier" for _, p in matched):
            raise ShipmentActionRefused("Order items cannot be fulfilled from a carrier warehouse")
        needs: dict = {}
        for item, product in matched:
            current = needs.get(product.id, (product, 0))
            needs[product.id] = (product, current[1] + int(item.quantity))
        try:
            with self.db.begin_nested():
                self.inventory.release(shipment)
                self.inventory.reserve(shipment, [(p, warehouse.id, q) for p, q in needs.values()])
        except InsufficientStock as exc:
            raise ShipmentActionRefused("Not enough stock in that warehouse") from exc
        shipment.carrier_account_id, shipment.warehouse_id, shipment.fulfillment = (
            warehouse.carrier_account_id, warehouse.id, "carrier")
        shipment.next_attempt_at = _now()
        shipment.hold_reason = None
        self._set_meta(shipment, needs_confirmation=None, no_answer=None)
        self._audit(shipment, "dispatch_from", actor_key, {"warehouse_id": str(warehouse.id)})
        self.db.flush()
        return shipment

    def available_warehouses(self, shipment: Shipment, lock: bool = False) -> list[CarrierWarehouse]:
        """Warehouses of the order's route carriers that hold stock for every item.
        Read-only by default (no row locks: used by GET endpoints)."""
        order = self.db.get(Order, shipment.order_id)
        if order is None or order.store_id is None or not order.items:
            return []
        matched, unmatched = self.inventory.match_items(order.store_id, list(order.items))
        if unmatched or any(p.fulfillment != "carrier" for _, p in matched):
            return []
        needs: dict = {}
        for item, product in matched:
            current = needs.get(product.id, (product, 0))
            needs[product.id] = (product, current[1] + int(item.quantity))
        primary, fallback = self.settings_service.resolve_route(
            order.store_id, order.environment, self._wilaya_code(order))
        wilaya = self._wilaya_code(order)
        found: list[CarrierWarehouse] = []
        for account in (primary, fallback):
            if account is None:
                continue
            for warehouse in self._candidate_warehouses(account, wilaya):
                if all(self.inventory.available(p.id, warehouse.id, lock=lock) >= q for p, q in needs.values()):
                    found.append(warehouse)
        return found

    def available_warehouses_batch(self, shipments: list[Shipment], orders: dict | None = None,
                                   by_sku_cache: dict | None = None) -> dict:
        """``available_warehouses`` for many shipments with one product load per store and one
        stock load for the page (read-only, no locks). Returns {shipment.id: [warehouse]}.
        ``by_sku_cache`` ({store_id: products by SKU}) is shared with the caller to avoid reloads."""
        from app.models.product import StockLevel
        orders = orders if orders is not None else {}
        result: dict = {s.id: [] for s in shipments}
        by_sku_cache = by_sku_cache if by_sku_cache is not None else {}
        plans: list = []
        product_ids: set = set()
        for shipment in shipments:
            order = orders.get(shipment.order_id) or self.db.get(Order, shipment.order_id)
            if order is None or order.store_id is None or not order.items:
                continue
            if order.store_id not in by_sku_cache:
                by_sku_cache[order.store_id] = self.inventory._products_by_sku(order.store_id)
            by_sku = by_sku_cache[order.store_id]
            needs: dict = {}
            ok = True
            for item in order.items:
                product = by_sku.get(self.inventory.normalize_sku(item.sku) or "")
                if product is None or product.fulfillment != "carrier":
                    ok = False
                    break
                current = needs.get(product.id, (product, 0))
                needs[product.id] = (product, current[1] + int(item.quantity))
            if ok:
                plans.append((shipment, order, needs))
                product_ids.update(needs)
        if not plans:
            return result
        levels = {(r[0], r[1]): r[2] - r[3] for r in self.db.query(
            StockLevel.product_id, StockLevel.warehouse_id, StockLevel.on_hand, StockLevel.reserved).filter(
            StockLevel.product_id.in_(product_ids)).all()}
        candidates: dict = {}
        for shipment, order, needs in plans:
            wilaya = self._wilaya_code(order)
            primary, fallback = self.settings_service.resolve_route(order.store_id, order.environment, wilaya)
            for account in (primary, fallback):
                if account is None:
                    continue
                key = (account.id, wilaya)
                if key not in candidates:
                    candidates[key] = self._candidate_warehouses(account, wilaya)
                for warehouse in candidates[key]:
                    if all(levels.get((p.id, warehouse.id), 0) >= q for p, q in needs.values()):
                        result[shipment.id].append(warehouse)
        return result
