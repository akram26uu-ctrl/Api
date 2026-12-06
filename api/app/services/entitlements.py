"""What the merchant's current plan allows: stores, store connections, shipping.

Refusals use HTTP 402 with a stable code in ``detail`` so the dashboard can
show an upgrade prompt. Existing data above a limit (e.g. two stores created
before a plan ended) is kept; only new additions are refused.
"""
from __future__ import annotations

from datetime import datetime, timezone

from fastapi import HTTPException, Request
from sqlalchemy.orm import Session

from app.core import billing_plans
from app.models.merchant import Merchant
from app.models.store import Store
from app.models.store_integration import StoreIntegration
from app.services.usage_service import plan_is_active

PLAN_REQUIRED = 402


def effective_plan_code(merchant: Merchant | None, now: datetime | None = None) -> str:
    if merchant is None:
        return billing_plans.FREE_PLAN_CODE
    if plan_is_active(merchant, now or datetime.now(timezone.utc)):
        return merchant.plan_code
    return billing_plans.FREE_PLAN_CODE


def limits(merchant: Merchant | None) -> billing_plans.Limits:
    return billing_plans.limits_for(effective_plan_code(merchant))


def shipping_allowed(merchant: Merchant | None, environment: str | None = None) -> bool:
    """TEST is open to every plan: it only reaches the simulated carrier, so a free
    merchant can try confirmation -> shipping before paying. LIVE follows the plan."""
    if environment == "test":
        return True
    return limits(merchant).shipping


def require_shipping(merchant: Merchant | None, environment: str | None = None) -> None:
    if not shipping_allowed(merchant, environment):
        raise HTTPException(PLAN_REQUIRED, "plan_feature_unavailable:shipping")


def require_store_slot(db: Session, merchant: Merchant) -> None:
    cap = limits(merchant).max_stores
    if cap is None:
        return
    count = db.query(Store).filter(Store.merchant_id == merchant.id, Store.is_active.is_(True)).count()
    if count >= cap:
        raise HTTPException(PLAN_REQUIRED, "plan_limit:stores")


def require_connection_slot(db: Session, merchant: Merchant) -> None:
    cap = limits(merchant).max_connections
    if cap is None:
        return
    count = db.query(StoreIntegration).filter(
        StoreIntegration.merchant_id == merchant.id, StoreIntegration.is_active.is_(True)).count()
    if count >= cap:
        raise HTTPException(PLAN_REQUIRED, "plan_limit:connections")


def summary(db: Session, merchant: Merchant) -> dict:
    current = limits(merchant)
    return {
        "plan_code": effective_plan_code(merchant),
        "shipping": current.shipping,
        "max_stores": current.max_stores,
        "max_connections": current.max_connections,
        "stores_used": db.query(Store).filter(Store.merchant_id == merchant.id, Store.is_active.is_(True)).count(),
        "connections_used": db.query(StoreIntegration).filter(
            StoreIntegration.merchant_id == merchant.id, StoreIntegration.is_active.is_(True)).count(),
    }


# Shipping actions that stay open without the shipping feature: reading, and
# winding down what already exists (cancel, refresh tracking, disable/remove a
# carrier, reject/archive/restore a held order).
SHIPPING_WIND_DOWN = ("/cancel", "/refresh", "/disable", "/reject", "/archive", "/restore")


def shipping_request_needs_plan(request: Request) -> bool:
    if request.method in ("GET", "HEAD", "OPTIONS", "DELETE"):
        return False
    return not request.url.path.rstrip("/").endswith(SHIPPING_WIND_DOWN)
