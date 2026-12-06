"""Billing: Ordium plans and prepaid credits, paid through Chargily Pay.

Merchant endpoints take the dashboard's LIVE key (billing is account-wide and
never test data). The Chargily webhook is public and authenticated by the
HMAC-SHA256 signature of the raw body.
"""
from starlette.concurrency import run_in_threadpool
import json
import logging
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.api.dependencies import get_database, require_api_scope
from app.models.api_key import ApiKey
from app.models.billing import BillingPayment
from app.services.billing import chargily
from app.services.billing import service as billing_service
from app.services.usage_service import get_live_usage

router = APIRouter(prefix="/billing", tags=["Billing"])
logger = logging.getLogger("ordium.billing")


def _live_merchant(api_key: ApiKey):
    if api_key.environment != "live":
        raise HTTPException(403, "billing_requires_live_key")
    if api_key.merchant is None:
        raise HTTPException(401, "Invalid or inactive API key")
    return api_key.merchant


class CheckoutRequest(BaseModel):
    kind: Literal["subscription", "credits"]
    code: str
    interval: Literal["month", "year"] | None = None
    payment_method: Literal["edahabia", "cib"] = "edahabia"
    locale: Literal["ar", "fr", "en"] = "ar"


@router.get("/catalog")
def get_catalog(db: Session = Depends(get_database), api_key: ApiKey = Depends(require_api_scope("metrics:read"))):
    merchant = _live_merchant(api_key)
    usage = get_live_usage(db, merchant)
    db.commit()
    from app.services import entitlements
    return {**billing_service.catalog(merchant), "usage": usage, "entitlements": entitlements.summary(db, merchant)}


@router.get("/payments")
def list_payments(
    limit: int = Query(default=20, ge=1, le=100),
    db: Session = Depends(get_database),
    api_key: ApiKey = Depends(require_api_scope("metrics:read")),
):
    merchant = _live_merchant(api_key)
    rows = (
        db.query(BillingPayment)
        .filter(BillingPayment.merchant_id == merchant.id, BillingPayment.chargily_checkout_id.isnot(None))
        .order_by(BillingPayment.created_at.desc())
        .limit(limit)
        .all()
    )
    return {"items": [billing_service.serialize_payment(row) for row in rows]}


@router.get("/payments/{payment_id}")
def get_payment(payment_id: UUID, db: Session = Depends(get_database),
                api_key: ApiKey = Depends(require_api_scope("metrics:read"))):
    merchant = _live_merchant(api_key)
    payment = billing_service.refresh_payment(db, merchant, payment_id)
    if payment is None:
        raise HTTPException(404, "Payment not found")
    return billing_service.serialize_payment(payment)


@router.post("/checkout", status_code=201)
def create_checkout(data: CheckoutRequest, request: Request, db: Session = Depends(get_database),
                    api_key: ApiKey = Depends(require_api_scope("keys:manage"))):
    merchant = _live_merchant(api_key)
    try:
        payment = billing_service.start_checkout(
            db, merchant, kind=data.kind, code=data.code, interval=data.interval,
            payment_method=data.payment_method, locale=data.locale,
        )
    except billing_service.BillingError as exc:
        db.rollback()
        raise HTTPException(exc.status_code, exc.code) from exc
    from app.services.audit_service import AuditService
    AuditService(db).record(
        action="billing.checkout_created", resource_type="billing_payment", resource_id=payment.id,
        merchant_id=merchant.id, api_key_id=api_key.id, environment="live",
        request_id=getattr(request.state, "request_id", None),
        metadata={"kind": payment.kind, "product": payment.product_code, "interval": payment.interval,
                  "amount_dzd": payment.amount_dzd},
    )
    db.commit()
    return {"payment_id": str(payment.id), "checkout_url": payment.checkout_url}


@router.post("/chargily/webhook")
async def chargily_webhook(request: Request, db: Session = Depends(get_database)):
    raw = await request.body()
    signature = request.headers.get("signature")
    if not signature:
        raise HTTPException(400, "Missing signature")
    if not chargily.verify_signature(raw, signature):
        raise HTTPException(403, "Invalid signature")
    try:
        event = json.loads(raw or b"{}")
    except ValueError as exc:
        raise HTTPException(400, "Invalid JSON") from exc
    if not isinstance(event, dict):
        raise HTTPException(400, "Invalid event")
    def _process():
        result = billing_service.handle_webhook_event(db, event)
        db.commit()
        return result

    try:
        # Sync DB work off the event loop so a burst of webhooks cannot stall the API.
        result = await run_in_threadpool(_process)
    except Exception:
        await run_in_threadpool(db.rollback)
        logger.exception("Chargily webhook processing failed")
        # 500 makes Chargily retry; fulfilment is idempotent.
        raise HTTPException(500, "Processing failed")
    logger.info("Chargily event %s (%s): %s", event.get("id"), event.get("type"), result)
    return {"received": True}
