import logging
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy import or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.dependencies import get_database, require_api_scope
from app.api.store_scope import requested_store_id
from app.models.api_key import ApiKey
from app.models.carrier_account import CarrierAccount
from app.models.carrier_warehouse import CarrierWarehouse
from app.models.order import Order
from app.models.product import Product, ProductCarrierLink, StockDeposit, StockLevel, StockMovement
from app.models.shipment import Shipment
from app.models.store import Store
from app.schemas.inventory import (
    DepositCreate, DepositResponse, DepositStatusUpdate, MovementPage, ProductBulkCreate, ProductBulkResponse,
    ProductCreate, ProductLinkCreate, ProductListItem, ProductResponse, ProductUpdate, StockRow, StockSet, StockSetResponse,
    UnmappedProduct,
)
from app.services import inventory_service
from app.services.carrier_account_service import CarrierAccountService
from app.services.inventory_service import InventoryService
from app.services.shipping_settings_service import ShippingSettingsService

router = APIRouter(prefix="/inventory", tags=["Inventory"])
DEPOSIT_ORDER = {"in_transit": 0, "counting": 1, "received": 2}
logger = logging.getLogger(__name__)


def _reevaluate_holds(db: Session, store_id: UUID, environment: str) -> None:
    """A product change may fix the cause of stock holds; never fails the request."""
    from app.services.shipping_service import ShippingService
    try:
        with db.begin_nested():
            service = ShippingService(db)
            for env in ("live", "test"):  # a product change applies to both environments of the store
                service.reevaluate_store_holds(store_id, env)
        db.commit()
    except Exception:
        db.rollback()
        logger.exception("hold re-evaluation failed for store %s", store_id)


def _store_ids(db: Session, api_key: ApiKey, store_id: str | None) -> list[UUID]:
    selected = requested_store_id(db, api_key, store_id)
    if selected is not None:
        return [selected]
    return [row[0] for row in db.query(Store.id).filter(Store.merchant_id == api_key.merchant_id)]


def _write_store(db: Session, api_key: ApiKey, store_id: str | None) -> UUID:
    selected = requested_store_id(db, api_key, store_id)
    if selected is None:
        raise HTTPException(422, "store_id_required")
    return selected


def _store_main_category(db: Session, store_id) -> str | None:
    from app.models.store import Store
    store = db.get(Store, store_id)
    categories = list(store.product_categories or []) if store is not None else []
    return categories[0] if categories else None


def _get_product(db: Session, api_key: ApiKey, product_id: str, store_id: str | None) -> Product:
    try:
        parsed = UUID(product_id)
    except ValueError as exc:
        raise HTTPException(404, "Product not found") from exc
    product = db.query(Product).filter(
        Product.id == parsed, Product.merchant_id == api_key.merchant_id,
        Product.store_id.in_(_store_ids(db, api_key, store_id))).first()
    if product is None:
        raise HTTPException(404, "Product not found")
    return product


def _get_account(db: Session, api_key: ApiKey, account_id: UUID, store: UUID) -> CarrierAccount:
    account = db.query(CarrierAccount).filter(
        CarrierAccount.id == account_id, CarrierAccount.merchant_id == api_key.merchant_id,
        CarrierAccount.environment == api_key.environment, CarrierAccount.store_id == store).first()
    if account is None:
        raise HTTPException(404, "Carrier account not found")
    return account


@router.get("/products", response_model=list[ProductListItem])
def list_products(store_id: str | None = Query(default=None), db: Session = Depends(get_database),
                  api_key: ApiKey = Depends(require_api_scope("inventory:read"))):
    products = db.query(Product).filter(
        Product.merchant_id == api_key.merchant_id, Product.store_id.in_(_store_ids(db, api_key, store_id))
    ).order_by(Product.created_at.asc(), Product.sku.asc()).all()
    links: dict = {}
    if products:
        for link in db.query(ProductCarrierLink).filter(ProductCarrierLink.product_id.in_([p.id for p in products])):
            links.setdefault(link.product_id, []).append(
                {"carrier_account_id": link.carrier_account_id, "external_product_id": link.external_product_id})
    return [{**ProductResponse.model_validate(p).model_dump(), "links": links.get(p.id, [])} for p in products]


@router.post("/products", response_model=ProductResponse, status_code=status.HTTP_201_CREATED)
def create_product(data: ProductCreate, store_id: str | None = Query(default=None), db: Session = Depends(get_database),
                   api_key: ApiKey = Depends(require_api_scope("inventory:write"))):
    selected = _write_store(db, api_key, store_id)
    service = InventoryService(db)
    sku = data.sku.strip()
    if not service.normalize_sku(sku):
        raise HTTPException(422, "sku_required")
    if service.find_by_sku(selected, sku) is not None:
        raise HTTPException(409, "sku_already_exists")
    product = Product(merchant_id=api_key.merchant_id, store_id=selected, sku=sku, name=data.name.strip(),
                      fulfillment=data.fulfillment, weight_grams=data.weight_grams,
                      category=data.category or _store_main_category(db, selected))
    db.add(product)
    db.commit()
    _reevaluate_holds(db, selected, api_key.environment)
    db.refresh(product)
    return product


@router.post("/products/bulk", response_model=ProductBulkResponse, status_code=status.HTTP_201_CREATED)
def bulk_create_products(data: ProductBulkCreate, store_id: str | None = Query(default=None),
                         db: Session = Depends(get_database),
                         api_key: ApiKey = Depends(require_api_scope("inventory:write"))):
    selected = _write_store(db, api_key, store_id)
    account = _get_account(db, api_key, data.carrier_account_id, selected) if data.carrier_account_id else None
    service = InventoryService(db)
    known = set(service._products_by_sku(selected))
    linked: set[str] = set()
    if account is not None:
        linked = {row[0] for row in db.query(ProductCarrierLink.external_product_id).filter(
            ProductCarrierLink.carrier_account_id == account.id)}
    created: list[Product] = []
    skipped: list[str] = []
    main_category = _store_main_category(db, selected)
    for item in data.items:
        sku = item.sku.strip()
        key = service.normalize_sku(sku)
        if not key or key in known:
            skipped.append(sku)
            continue
        known.add(key)
        product = Product(merchant_id=api_key.merchant_id, store_id=selected, sku=sku, name=item.name.strip(),
                          fulfillment=item.fulfillment, weight_grams=item.weight_grams,
                          category=item.category or main_category)
        db.add(product)
        db.flush()
        created.append(product)
        if account is not None and item.fulfillment == "carrier" and sku not in linked:
            linked.add(sku)
            db.add(ProductCarrierLink(product_id=product.id, carrier_account_id=account.id, external_product_id=sku))
    db.commit()
    _reevaluate_holds(db, selected, api_key.environment)
    for product in created:
        db.refresh(product)
    return {"created": created, "skipped": skipped}


@router.get("/products/unmapped", response_model=list[UnmappedProduct])
def unmapped_products(store_id: str | None = Query(default=None), db: Session = Depends(get_database),
                      api_key: ApiKey = Depends(require_api_scope("inventory:read"))):
    from app.models.order_item import OrderItem
    stores = _store_ids(db, api_key, store_id)
    rows = db.query(OrderItem.sku, OrderItem.product_name, Shipment.store_id).join(
        Order, Order.id == OrderItem.order_id).join(Shipment, Shipment.order_id == Order.id).filter(
        Shipment.merchant_id == api_key.merchant_id, Shipment.environment == api_key.environment,
        Shipment.hold_reason == "unmapped_product", Shipment.store_id.in_(stores)).all()
    service = InventoryService(db)
    known = {s: service._products_by_sku(s) for s in stores}
    seen: dict = {}
    for sku, name, row_store in rows:
        key = service.normalize_sku(sku)
        if key and key in known.get(row_store, {}):
            continue
        seen.setdefault((key, name if key is None else None), UnmappedProduct(sku=key, display_sku=(sku or '').strip() or None if key else None, name=name))
    return list(seen.values())


@router.put("/products/{product_id}", response_model=ProductResponse)
def update_product(product_id: str, data: ProductUpdate, store_id: str | None = Query(default=None),
                   db: Session = Depends(get_database), api_key: ApiKey = Depends(require_api_scope("inventory:write"))):
    product = _get_product(db, api_key, product_id, store_id)
    sku_changed = False
    if data.sku is not None and data.sku.strip() != product.sku:
        service = InventoryService(db)
        new_sku = data.sku.strip()
        key = service.normalize_sku(new_sku)
        if not key:
            raise HTTPException(422, "sku_required")
        clash = next((p for p in db.query(Product).filter(
            Product.store_id == product.store_id, Product.id != product.id)
            if service.normalize_sku(p.sku) == key), None)
        if clash is not None:
            raise HTTPException(409, "sku_already_exists")
        product.sku = new_sku
        sku_changed = True
    if data.name is not None:
        product.name = data.name.strip()
    fulfillment_changed = data.fulfillment is not None and data.fulfillment != product.fulfillment
    if data.fulfillment is not None:
        product.fulfillment = data.fulfillment
    if "weight_grams" in data.model_fields_set:
        product.weight_grams = data.weight_grams
    if "category" in data.model_fields_set:
        product.category = data.category
    db.commit()
    if fulfillment_changed or sku_changed:
        _reevaluate_holds(db, product.store_id, api_key.environment)
    db.refresh(product)
    return product


@router.delete("/products/{product_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_product(product_id: str, store_id: str | None = Query(default=None), db: Session = Depends(get_database),
                   api_key: ApiKey = Depends(require_api_scope("inventory:write"))):
    product = _get_product(db, api_key, product_id, store_id)
    if db.query(StockLevel.id).filter(StockLevel.product_id == product.id,
                                      or_(StockLevel.on_hand > 0, StockLevel.reserved > 0)).first() is not None:
        raise HTTPException(409, "product_has_stock")
    store = product.store_id
    # Explicit deletes so behaviour does not depend on the database enforcing ON DELETE CASCADE.
    for model in (ProductCarrierLink, StockMovement, StockLevel):
        db.query(model).filter(model.product_id == product.id).delete(synchronize_session=False)
    db.delete(product)
    db.commit()
    _reevaluate_holds(db, store, api_key.environment)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


def _after_commit_safely(db: Session, action, label: str, product_id: UUID) -> None:
    """Hooks run after the quantity is committed; their failure must not fail the request."""
    try:
        with db.begin_nested():
            action()
        db.commit()
    except Exception:
        db.rollback()
        logger.exception("%s failed for product %s", label, product_id)


@router.put("/products/{product_id}/stock", response_model=StockSetResponse)
def set_product_stock(product_id: str, data: StockSet, store_id: str | None = Query(default=None),
                      db: Session = Depends(get_database),
                      api_key: ApiKey = Depends(require_api_scope("inventory:write"))):
    product = _get_product(db, api_key, product_id, store_id)
    service = InventoryService(db)
    pid = product.id
    wid = data.warehouse_id
    if wid is not None:
        warehouse = db.query(CarrierWarehouse).join(
            CarrierAccount, CarrierAccount.id == CarrierWarehouse.carrier_account_id).filter(
            CarrierWarehouse.id == wid, CarrierAccount.merchant_id == api_key.merchant_id,
            CarrierAccount.store_id == product.store_id).first()
        if warehouse is None:
            raise HTTPException(404, "Warehouse not found")
    if data.quantity is None:
        level = service._level(pid, wid)
        if level is None:
            return {"product_id": pid, "tracked": False, "on_hand": 0, "reserved": 0}
        if level.reserved > 0:
            db.rollback()
            raise HTTPException(409, "stock_reserved")
        if level.on_hand != 0:
            service._move(pid, wid, -level.on_hand, "adjustment")
        db.delete(level)
        db.commit()
        _reevaluate_holds(db, product.store_id, api_key.environment)
        return {"product_id": pid, "tracked": False, "on_hand": 0, "reserved": 0}
    level = service._level(pid, wid, create=True)
    if data.quantity < level.reserved:
        db.rollback()
        raise HTTPException(409, "below_reserved")
    delta = data.quantity - level.on_hand
    level.on_hand = data.quantity
    if delta != 0:
        service._move(pid, wid, delta, "adjustment")
    reserved = level.reserved
    store = product.store_id
    db.commit()
    if delta > 0:
        _after_commit_safely(db, lambda: inventory_service.on_stock_increased({pid}, db), "stock increase hook", pid)
    elif delta < 0:
        _after_commit_safely(db, lambda: InventoryService(db).check_stock_alerts({pid}), "stock alerts", pid)
    _reevaluate_holds(db, store, api_key.environment)
    return {"product_id": pid, "tracked": True, "on_hand": data.quantity, "reserved": reserved}


@router.post("/products/{product_id}/links", status_code=status.HTTP_201_CREATED)
def link_product(product_id: str, data: ProductLinkCreate, store_id: str | None = Query(default=None),
                 db: Session = Depends(get_database), api_key: ApiKey = Depends(require_api_scope("inventory:write"))):
    product = _get_product(db, api_key, product_id, store_id)
    account = _get_account(db, api_key, data.carrier_account_id, product.store_id)
    CarrierAccountService(db).ensure_warehouses(account)
    clash = db.query(ProductCarrierLink).filter(
        ProductCarrierLink.carrier_account_id == account.id,
        ProductCarrierLink.external_product_id == data.external_product_id,
        ProductCarrierLink.product_id != product.id,
    ).first()
    if clash is not None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT,
                            detail="This carrier product is already linked to another product")
    link = db.query(ProductCarrierLink).filter_by(product_id=product.id, carrier_account_id=account.id).first()
    if link is None:
        link = ProductCarrierLink(product_id=product.id, carrier_account_id=account.id,
                                  external_product_id=data.external_product_id)
        db.add(link)
    else:
        link.external_product_id = data.external_product_id
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT,
                            detail="This carrier product is already linked to another product")
    _reevaluate_holds(db, product.store_id, api_key.environment)
    return {"product_id": product.id, "carrier_account_id": account.id, "external_product_id": data.external_product_id}


@router.get("/stock", response_model=list[StockRow])
def list_stock(store_id: str | None = Query(default=None), refresh: int = Query(default=0),
               db: Session = Depends(get_database), api_key: ApiKey = Depends(require_api_scope("inventory:read"))):
    service = InventoryService(db)
    stores = _store_ids(db, api_key, store_id)
    if refresh == 1:
        adapter_for = CarrierAccountService(db).adapter_for
        for sid in stores:
            service.refresh_store(sid, api_key.environment, adapter_for)
        db.commit()
    products = db.query(Product).filter(
        Product.merchant_id == api_key.merchant_id, Product.store_id.in_(stores)).order_by(Product.sku.asc()).all()
    ids = [p.id for p in products]
    levels: dict = {}
    if ids:
        rows = db.query(StockLevel, CarrierWarehouse.name, CarrierAccount.environment).outerjoin(
            CarrierWarehouse, CarrierWarehouse.id == StockLevel.warehouse_id).outerjoin(
            CarrierAccount, CarrierAccount.id == CarrierWarehouse.carrier_account_id).filter(
            StockLevel.product_id.in_(ids)).all()
        for level, wh_name, env in rows:
            if level.warehouse_id is not None and env != api_key.environment:
                continue
            levels.setdefault(level.product_id, []).append((level, wh_name))
    linked = {row[0] for row in db.query(ProductCarrierLink.product_id).filter(ProductCarrierLink.product_id.in_(ids))} if ids else set()
    # Inbound is computed from deposits not yet received (the stored column is never written).
    by_store_sku: dict = {}
    for p in sorted(products, key=lambda p: p.created_at):
        key = service.normalize_sku(p.sku)
        if key:
            by_store_sku.setdefault((p.store_id, key), p)
    inbound_by: dict = {}  # product_id -> {warehouse_id: qty}
    inbound_names: dict = {}
    if products:
        deposits = _deposit_query(db, api_key, stores).outerjoin(
            CarrierWarehouse, CarrierWarehouse.id == StockDeposit.warehouse_id).filter(
            StockDeposit.status != "received").with_entities(
            StockDeposit.warehouse_id, StockDeposit.lines, CarrierAccount.store_id, CarrierWarehouse.name).all()
        for wh_id, lines, dep_store, wh_name in deposits:
            inbound_names[wh_id] = wh_name
            for line in lines or []:
                qty = int(line.get("quantity") or 0)
                product = by_store_sku.get((dep_store, service.normalize_sku(line.get("sku")) or ""))
                if qty > 0 and product is not None:
                    per_wh = inbound_by.setdefault(product.id, {})
                    per_wh[wh_id] = per_wh.get(wh_id, 0) + qty
    averages = {sid: service.daily_averages(sid, api_key.environment) for sid in {p.store_id for p in products}}
    low_days: dict = {}
    result = []
    for p in products:
        real = levels.get(p.id, [])
        on_hand = sum(l.on_hand for l, _ in real)
        reserved = sum(l.reserved for l, _ in real)
        available = on_hand - reserved
        locations = [{"warehouse_id": l.warehouse_id, "warehouse_name": n, "on_hand": l.on_hand,
                      "reserved": l.reserved, "inbound": l.inbound} for l, n in real]
        pending = inbound_by.get(p.id, {})
        for wh_id, qty in pending.items():
            loc = next((x for x in locations if wh_id is not None and x["warehouse_id"] == wh_id), None)
            if loc is not None:
                loc["inbound"] += qty
            elif wh_id is not None:
                locations.append({"warehouse_id": wh_id, "warehouse_name": inbound_names.get(wh_id),
                                  "on_hand": 0, "reserved": 0, "inbound": qty})
        locations.sort(key=lambda x: x["warehouse_name"] or "")
        inbound = sum(l.inbound for l, _ in real) + sum(pending.values())
        low = False
        if p.fulfillment == "carrier":  # same rule as InventoryService.is_low, without per-product queries
            avg = averages[p.store_id].get(service.normalize_sku(p.sku) or "", 0)
            if avg > 0 and available > 0:
                if p.store_id not in low_days:
                    low_days[p.store_id] = ShippingSettingsService(db).get_or_default(p.store_id).low_stock_days
                low = available / avg < low_days[p.store_id]
        in_carrier_warehouse = any(l.warehouse_id is not None for l, _ in real)
        if p.fulfillment == "merchant":
            state = "merchant"
        elif p.id not in linked and not in_carrier_warehouse:
            state = "unmapped"
        elif available <= 0:
            state = "out"
        elif low:
            state = "low"
        else:
            state = "ok"
        result.append({
            "product_id": p.id, "store_id": p.store_id, "sku": p.sku, "name": p.name, "fulfillment": p.fulfillment,
            "locations": locations,
            "total_on_hand": on_hand, "total_reserved": reserved, "total_inbound": inbound,
            "total_available": available, "is_low": low, "status": state,
        })
    return result


def _deposit_query(db: Session, api_key: ApiKey, stores: list[UUID]):
    return db.query(StockDeposit).join(CarrierAccount, CarrierAccount.id == StockDeposit.carrier_account_id).filter(
        StockDeposit.merchant_id == api_key.merchant_id, CarrierAccount.environment == api_key.environment,
        CarrierAccount.store_id.in_(stores))


@router.get("/deposits", response_model=list[DepositResponse])
def list_deposits(store_id: str | None = Query(default=None), db: Session = Depends(get_database),
                  api_key: ApiKey = Depends(require_api_scope("inventory:read"))):
    return _deposit_query(db, api_key, _store_ids(db, api_key, store_id)).order_by(StockDeposit.created_at.desc()).all()


@router.post("/deposits", response_model=DepositResponse, status_code=status.HTTP_201_CREATED)
def create_deposit(data: DepositCreate, store_id: str | None = Query(default=None), db: Session = Depends(get_database),
                   api_key: ApiKey = Depends(require_api_scope("inventory:write"))):
    selected = _write_store(db, api_key, store_id)
    account = _get_account(db, api_key, data.carrier_account_id, selected)
    if data.warehouse_id is None:
        raise HTTPException(422, "warehouse_required")  # deposits credit a carrier warehouse only
    if db.query(CarrierWarehouse.id).filter(
            CarrierWarehouse.id == data.warehouse_id, CarrierWarehouse.carrier_account_id == account.id).first() is None:
        raise HTTPException(404, "Warehouse not found")
    deposit = StockDeposit(merchant_id=api_key.merchant_id, carrier_account_id=account.id,
                           warehouse_id=data.warehouse_id, reference=data.reference.strip(), status="in_transit",
                           lines=[line.model_dump() for line in data.lines])
    db.add(deposit)
    db.commit()
    db.refresh(deposit)
    return deposit


@router.post("/deposits/{deposit_id}/status", response_model=DepositResponse)
def update_deposit_status(deposit_id: str, data: DepositStatusUpdate, store_id: str | None = Query(default=None),
                          db: Session = Depends(get_database),
                          api_key: ApiKey = Depends(require_api_scope("inventory:write"))):
    try:
        parsed = UUID(deposit_id)
    except ValueError as exc:
        raise HTTPException(404, "Deposit not found") from exc
    deposit = _deposit_query(db, api_key, _store_ids(db, api_key, store_id)).filter(StockDeposit.id == parsed).first()
    if deposit is None:
        raise HTTPException(404, "Deposit not found")
    if DEPOSIT_ORDER[data.status] <= DEPOSIT_ORDER[deposit.status]:
        raise HTTPException(409, "invalid_deposit_transition")
    if data.status == "received":
        try:
            InventoryService(db).receive_deposit(deposit)
        except ValueError as exc:
            db.rollback()
            raise HTTPException(422, str(exc)) from exc
    else:
        deposit.status = data.status
    db.commit()
    db.refresh(deposit)
    return deposit


@router.get("/movements", response_model=MovementPage)
def list_movements(store_id: str | None = Query(default=None), page: int = Query(default=1, ge=1),
                   limit: int = Query(default=50, ge=1, le=200), db: Session = Depends(get_database),
                   api_key: ApiKey = Depends(require_api_scope("inventory:read"))):
    query = db.query(StockMovement).join(Product, Product.id == StockMovement.product_id).outerjoin(
        CarrierWarehouse, CarrierWarehouse.id == StockMovement.warehouse_id).outerjoin(
        CarrierAccount, CarrierAccount.id == CarrierWarehouse.carrier_account_id).filter(
        Product.merchant_id == api_key.merchant_id, Product.store_id.in_(_store_ids(db, api_key, store_id)),
        or_(StockMovement.warehouse_id.is_(None), CarrierAccount.environment == api_key.environment))
    total = query.count()
    rows = query.order_by(StockMovement.occurred_at.desc(), StockMovement.id.desc()).offset(
        (page - 1) * limit).limit(limit).all()
    return {"data": rows, "pagination": {"total": total, "page": page, "limit": limit,
                                         "total_pages": (total + limit - 1) // limit if total else 1}}
