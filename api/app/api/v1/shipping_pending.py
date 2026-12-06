from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session, selectinload

from app.api.dependencies import get_database, require_api_scope, require_shipping_plan
from app.api.v1.shipments import (
    customer_name, get_shipment, latest_assessment, scoped_shipments, shipment_dict, wilaya_of,
)
from app.models.api_key import ApiKey
from app.models.shipment import Shipment
from app.models.order import Order
from app.models.risk_assessment import RiskAssessment
from app.models.order_item import OrderItem
from app.models.product import Product
from app.schemas.shipping import DispatchFromRequest, LinkItemRequest
from app.services.inventory_service import InventoryService
from app.services.shipping_service import ShipmentActionRefused, ShippingService

router = APIRouter(prefix="/shipping/pending", tags=["Shipping"], dependencies=[Depends(require_shipping_plan)])

REASON_HOLDS = {
    # Risk and reachability decisions; product and stock problems have their own tab, so a
    # risk-free order held only for an unlinked product is not listed as "for review".
    "review": ("review", "no_answer", "no_store"),
    "stock": ("out_of_stock", "unmapped_product", "mixed_source"),
    "rejected": ("rejected",),
}
ALL_PENDING_HOLDS = tuple(h for holds in REASON_HOLDS.values() for h in holds)


def _latest_assessments(db: Session, order_ids: set) -> dict:
    """Latest assessment per order for a page, in one query (events preloaded)."""
    if not order_ids:
        return {}
    rows = db.query(RiskAssessment).options(selectinload(RiskAssessment.events)).filter(
        RiskAssessment.order_id.in_(order_ids)).order_by(
        RiskAssessment.created_at.desc(), RiskAssessment.id.desc()).all()
    latest: dict = {}
    for row in rows:
        latest.setdefault(row.order_id, row)
    return latest


ITEM_HOLDS = ("unmapped_product", "out_of_stock")


def _order_lines_batch(db: Session, shipments: list, orders: dict, by_sku_cache: dict) -> dict:
    """Order lines (with matched product and free merchant stock) for the page's item holds, with one
    product load per store and one stock load. Returns {shipment.id: [line]}."""
    from app.models.product import StockLevel
    inventory = InventoryService(db)
    plans = []
    for shipment in shipments:
        order = orders.get(shipment.order_id)
        if shipment.hold_reason not in ITEM_HOLDS or order is None or order.store_id is None:
            continue
        if order.store_id not in by_sku_cache:
            by_sku_cache[order.store_id] = inventory._products_by_sku(order.store_id)
        by_sku = by_sku_cache[order.store_id]
        plans.append((shipment, [(item, by_sku.get(inventory.normalize_sku(item.sku) or ""))
                                 for item in sorted(order.items, key=lambda i: i.product_name or "")]))
    merchant_ids = {p.id for _, lines in plans for _, p in lines if p is not None and p.fulfillment == "merchant"}
    levels = {r[0]: r[1] - r[2] for r in db.query(StockLevel.product_id, StockLevel.on_hand, StockLevel.reserved).filter(
        StockLevel.product_id.in_(merchant_ids), StockLevel.warehouse_id.is_(None)).all()} if merchant_ids else {}
    return {shipment.id: [
        {"id": str(item.id), "name": item.product_name, "sku": item.sku, "quantity": item.quantity,
         "product_id": str(product.id) if product else None, "product_name": product.name if product else None,
         "available": levels.get(product.id) if product is not None and product.fulfillment == "merchant" else None}
        for item, product in lines] for shipment, lines in plans}


def _item(db: Session, service: ShippingService, shipment, orders: dict | None = None,
          assessments: dict | None = None, warehouses: dict | None = None, lines: dict | None = None) -> dict:
    order = orders.get(shipment.order_id) if orders is not None else db.get(Order, shipment.order_id)
    assessment = assessments.get(shipment.order_id) if assessments is not None else latest_assessment(
        db, shipment.order_id)
    events = sorted(assessment.events, key=lambda e: abs(e.score_impact), reverse=True)[:3] if assessment else []
    return {
        "shipment_id": str(shipment.id), "order_id": str(shipment.order_id),
        "external_order_id": order.external_order_id if order else None,
        "customer_name": customer_name(order), "wilaya": wilaya_of(order),
        "customer_phone": order.phone_identifier.phone if order is not None and order.phone_identifier else None,
        "cod_amount": shipment.cod_amount, "currency": order.currency if order else None,
        "created_at": shipment.created_at, "hold_reason": shipment.hold_reason,
        "risk_score": assessment.score if assessment else None,
        "risk_decision": assessment.decision.value if assessment else None,
        "reasons": [e.event_type.value for e in events],
        "available_warehouses": [
            {"id": str(w.id), "carrier_account_id": str(w.carrier_account_id), "name": w.name,
             "wilaya_code": w.wilaya_code}
            for w in (warehouses[shipment.id] if warehouses is not None else service.available_warehouses(shipment))
        ] if shipment.hold_reason == "out_of_stock" else [],
        "items": (lines if lines is not None else _order_lines_batch(
            db, [shipment], {order.id: order} if order else {}, {})).get(shipment.id, []),
    }


@router.get("")
def list_pending(
    reason: str | None = Query(default=None, pattern="^(review|stock|rejected)$"),
    page: int = Query(default=1, ge=1),
    limit: int = Query(default=20, ge=1, le=100),
    store_id: str | None = Query(default=None),
    db: Session = Depends(get_database),
    api_key: ApiKey = Depends(require_api_scope("shipping:read")),
):
    base, selected = scoped_shipments(db, api_key, store_id)
    # Self-heal: review/reject orders that never got a held shipment must still reach this queue.
    try:
        if ShippingService(db).backfill_decision_holds(api_key.merchant_id, api_key.environment, selected):
            db.commit()
    except Exception:
        db.rollback()
    base = base.filter(Shipment.status == "pending_dispatch", Shipment.hold_reason.in_(ALL_PENDING_HOLDS))
    counts = {name: base.filter(Shipment.hold_reason.in_(holds)).count() for name, holds in REASON_HOLDS.items()}
    query = base.filter(Shipment.hold_reason.in_(REASON_HOLDS[reason])) if reason else base
    total = query.count()
    rows = query.order_by(Shipment.created_at.desc(), Shipment.id.desc()).offset((page - 1) * limit).limit(limit).all()
    service = ShippingService(db)
    order_ids = {s.order_id for s in rows}
    orders = {o.id: o for o in db.query(Order).options(
        selectinload(Order.address_identifier), selectinload(Order.phone_identifier), selectinload(Order.items)).filter(
        Order.id.in_(order_ids))} if order_ids else {}
    assessments = _latest_assessments(db, order_ids)
    stock_rows = [s for s in rows if s.hold_reason == "out_of_stock"]
    by_sku_cache: dict = {}
    lines = _order_lines_batch(db, rows, orders, by_sku_cache)
    warehouses = service.available_warehouses_batch(stock_rows, orders, by_sku_cache)
    return {
        "data": [_item(db, service, s, orders, assessments, warehouses, lines) for s in rows], "counts": counts,
        "pagination": {"total": total, "page": page, "limit": limit,
                       "total_pages": (total + limit - 1) // limit if total else 1},
    }


def _act(db: Session, api_key: ApiKey, shipment_id: str, store_id: str | None, call):
    shipment = get_shipment(db, api_key, shipment_id, store_id, lock=True)
    try:
        call(ShippingService(db), shipment)
    except ShipmentActionRefused as exc:
        db.rollback()
        raise HTTPException(409, str(exc)) from exc
    db.commit()
    db.refresh(shipment)
    return shipment_dict(shipment, db.get(Order, shipment.order_id))


def _simple(action: str):
    def endpoint(shipment_id: str, store_id: str | None = Query(default=None), db: Session = Depends(get_database),
                 api_key: ApiKey = Depends(require_api_scope("shipping:write"))):
        return _act(db, api_key, shipment_id, store_id, lambda svc, sh: getattr(svc, action)(sh, api_key.id))
    endpoint.__name__ = f"pending_{action}"
    return endpoint


for _action in ("approve", "reject", "restore", "archive"):
    router.add_api_route(f"/{{shipment_id}}/{_action}", _simple(_action), methods=["POST"])


@router.post("/{shipment_id}/dispatch-from")
def dispatch_from(shipment_id: str, data: DispatchFromRequest, store_id: str | None = Query(default=None),
                  db: Session = Depends(get_database), api_key: ApiKey = Depends(require_api_scope("shipping:write"))):
    shipment = get_shipment(db, api_key, shipment_id, store_id)
    if shipment.hold_reason != "out_of_stock":
        raise HTTPException(409, "not_out_of_stock")
    return _act(db, api_key, shipment_id, store_id,
                lambda svc, sh: svc.dispatch_from(sh, data.warehouse_id, api_key.id))


@router.post("/{shipment_id}/link-item")
def link_item(shipment_id: str, data: LinkItemRequest, store_id: str | None = Query(default=None),
              db: Session = Depends(get_database), api_key: ApiKey = Depends(require_api_scope("shipping:write"))):
    """One-step linking from the pending page. The chosen product's SKU is written on this order line and
    on the same unlinked line (same SKU, or same name when there is no SKU) of the store's other held
    orders; then the store's stock holds are re-evaluated."""
    shipment = get_shipment(db, api_key, shipment_id, store_id)
    if shipment.hold_reason != "unmapped_product" or shipment.status != "pending_dispatch":
        raise HTTPException(409, "not_unmapped")
    order = db.get(Order, shipment.order_id)
    item = db.get(OrderItem, data.item_id)
    if order is None or order.store_id is None or item is None or item.order_id != order.id:
        raise HTTPException(404, "Item not found")
    inventory = InventoryService(db)
    if data.product_id is not None:
        product = db.get(Product, data.product_id)
        if product is None or product.store_id != order.store_id or product.merchant_id != api_key.merchant_id:
            raise HTTPException(404, "Product not found")
    elif data.create:
        sku = (item.sku or "").strip()
        product = inventory.find_by_sku(order.store_id, sku) if sku else None
        if product is None:
            while not sku or inventory.find_by_sku(order.store_id, sku) is not None:
                sku = f"P-{uuid4().hex[:8].upper()}"
            product = Product(merchant_id=api_key.merchant_id, store_id=order.store_id, sku=sku,
                              name=(item.product_name or sku).strip()[:255], fulfillment="merchant")
            db.add(product)
            db.flush()
    else:
        raise HTTPException(422, "product_id_or_create_required")

    old_key, old_name = inventory.normalize_sku(item.sku), (item.product_name or "").strip().casefold()
    held = db.query(OrderItem).join(Order, Order.id == OrderItem.order_id).join(
        Shipment, Shipment.order_id == Order.id).filter(
        Shipment.store_id == order.store_id, Shipment.environment == shipment.environment,
        Shipment.status == "pending_dispatch", Shipment.hold_reason == "unmapped_product").all()
    for line in {line.id: line for line in held}.values():
        same = inventory.normalize_sku(line.sku) == old_key if old_key else (
            line.sku is None or not inventory.normalize_sku(line.sku)) and (
            (line.product_name or "").strip().casefold() == old_name)
        if line.id == item.id or same:
            line.sku = product.sku
    db.commit()
    from app.api.v1.inventory import _reevaluate_holds
    _reevaluate_holds(db, order.store_id, shipment.environment)
    db.refresh(shipment)
    return _item(db, ShippingService(db), shipment)
