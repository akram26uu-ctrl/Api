from fastapi import APIRouter

from app.api.v1.risk_features import router as risk_features_router
from app.api.v1.audit import router as audit_router
from app.api.v1.webhooks import router as webhooks_router
from app.api.v1.api_keys import router as api_keys_router
from app.api.v1.orders import router as orders_router
from app.api.v1.order_confirmation_metrics import router as order_confirmation_metrics_router
from app.api.v1.order_outcomes import (
    router as order_outcomes_router,
)
from app.api.v1.risk_profile import router as risk_profile_router
from app.api.v1.phone_lists import router as phone_lists_router
from app.api.v1.risk_metrics import router as risk_metrics_router
from app.api.v1.identity_graph import router as identity_graph_router
from app.api.v1.notifications import router as notifications_router
from app.api.v1.stores import router as stores_router
from app.api.v1.usage import router as usage_router
from app.api.v1.integrations import router as integrations_router
from app.api.v1.integration_connections import router as integration_connections_router
from app.api.v1.whatsapp_webhook import router as whatsapp_webhook_router
from app.api.v1.confirmation_settings import router as confirmation_settings_router
from app.api.v1.inventory import router as inventory_router
from app.api.v1.shipping_carriers import router as shipping_carriers_router
from app.api.v1.shipping_settings import router as shipping_settings_router
from app.api.v1.carrier_webhooks import router as carrier_webhooks_router
from app.api.v1.shipments import router as shipments_router
from app.api.v1.shipping_pending import router as shipping_pending_router
from app.api.v1.analytics import router as analytics_router
from app.api.v1.geo import router as geo_router
from app.api.v1.billing import router as billing_router
from app.api.v1.confirmation_queue import orders_router as confirmation_claims_router, router as confirmation_queue_router


router = APIRouter(
    prefix="/api/v1",
)

router.include_router(
    orders_router,
)
router.include_router(order_confirmation_metrics_router)

router.include_router(
    order_outcomes_router,
)

router.include_router(
    risk_profile_router,
)
router.include_router(risk_metrics_router)
router.include_router(identity_graph_router)
router.include_router(notifications_router)
router.include_router(stores_router)
router.include_router(usage_router)
router.include_router(api_keys_router)
router.include_router(webhooks_router)
router.include_router(audit_router)
router.include_router(risk_features_router)
router.include_router(integrations_router)
router.include_router(integration_connections_router)
router.include_router(whatsapp_webhook_router)
router.include_router(confirmation_settings_router)
router.include_router(shipping_carriers_router)
router.include_router(inventory_router)
router.include_router(shipping_settings_router)
router.include_router(carrier_webhooks_router)
router.include_router(shipments_router)
router.include_router(shipping_pending_router)
router.include_router(analytics_router)
router.include_router(phone_lists_router)
router.include_router(geo_router)
router.include_router(billing_router)
router.include_router(confirmation_queue_router)
router.include_router(confirmation_claims_router)
