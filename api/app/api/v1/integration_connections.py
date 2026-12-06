import base64
import hashlib
import hmac
import json
import logging
import re
import secrets
from collections.abc import Mapping
from datetime import datetime, timezone
from uuid import UUID

from cryptography.fernet import Fernet, InvalidToken
from fastapi import APIRouter, Body, Depends, HTTPException, Request, Response
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field, field_validator
from sqlalchemy.orm import Session

from app.api.dependencies import get_database, require_api_scope
from app.core.config import settings
from app.models.api_key import ApiKey
from app.models.enums import MerchantStatus
from app.models.merchant import Merchant
from app.models.store import Store
from app.services.store_delivery_service import handle_unprocessable_delivery
from app.models.store_integration import StoreIntegration
from app.services.audit_service import AuditService
from app.services.notification_service import notify

logger = logging.getLogger("ordium.integrations")
router = APIRouter(prefix="/integrations", tags=["Store integrations"])
SUPPORTED_PLATFORMS = {"omniterra", "shopify", "woocommerce", "youcan", "ayor", "custom"}
# Platforms that cannot sign deliveries with a header ORDIUM can rely on: the secret travels
# as a token in the webhook URL instead (the usual protection for a Pub/Sub push endpoint).
URL_TOKEN_PLATFORMS = {"ayor"}
# Platforms whose webhooks are signed with a secret the platform issues (shown to the merchant
# in the platform admin) rather than one ORDIUM generates and the merchant pastes into the store.
PROVIDER_SIGNED_PLATFORMS = {"shopify", "youcan"}
# Placeholder stored until the merchant pastes the platform-issued secret. It is never revealed,
# so no delivery can verify against it: the connection stays closed until configured.
UNSET_SECRET_PREFIX = "ordium-unset:"
SHOPIFY_DOMAIN = re.compile(r"^[a-z0-9][a-z0-9-]*\.myshopify\.com$")


def public_base_url(request: Request) -> str:
    """Public origin for webhook URLs; falls back to the request origin (tests, local dev)."""
    configured = settings.public_api_base_url.strip().rstrip("/")
    return configured or str(request.base_url).rstrip("/")


def _cipher():
    # Dedicated key derivation context; supports SECRET_KEY_PREVIOUS during rotation.
    from app.core.secret_crypto import integration_fernet
    return integration_fernet()


def encrypt_webhook_secret(value: str) -> str:
    return _cipher().encrypt(value.encode("utf-8")).decode("ascii")


def decrypt_webhook_secret(value: str) -> str:
    try:
        return _cipher().decrypt(value.encode("ascii")).decode("utf-8")
    except (InvalidToken, ValueError, UnicodeDecodeError) as exc:
        raise HTTPException(503, "Integration secret cannot be decrypted; verify the ORDIUM encryption key") from exc


def _verify_signature(body: bytes, supplied: str | None, secret: str) -> bool:
    if not supplied or not secret:
        return False
    digest = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).digest()
    candidates = {digest.hex(), base64.b64encode(digest).decode("ascii")}
    normalized = supplied.strip()
    if normalized.lower().startswith("sha256="):
        normalized = normalized.split("=", 1)[1]
    return any(hmac.compare_digest(normalized, candidate) for candidate in candidates)


def _shopify_domain_matches(registered_domain: str, supplied_domain: str | None) -> bool:
    registered = registered_domain.strip().lower().rstrip(".")
    supplied = (supplied_domain or "").strip().lower().rstrip(".")
    return bool(registered and supplied) and hmac.compare_digest(registered, supplied)


def _ensure_store_scope(current: ApiKey, requested_store_id: UUID) -> None:
    """Reject attempts to manage a store outside a store-scoped API key."""
    if current.store_id is not None and requested_store_id != current.store_id:
        raise HTTPException(403, "API key is restricted to its store")


def _stable_event_id(
    platform: str,
    headers: Mapping[str, str],
    payload: dict,
    external_order_id: str,
) -> str:
    # Order-created events are deduplicated by the store's own order ID. Platform delivery IDs are
    # not reliable for this: WooCommerce derives X-WC-Webhook-Delivery-ID from the webhook ID and
    # the current second, so two orders delivered in the same batch shared one key and the second
    # order was rejected. Retries of one order still map to the same key.
    return f"{platform}:order:{external_order_id}"


class IntegrationCreate(BaseModel):
    store_id: UUID
    platform: str = Field(min_length=2, max_length=40, pattern=r"^[a-z][a-z0-9_-]*$")
    external_store_id: str = Field(min_length=1, max_length=255)
    display_name: str = Field(min_length=2, max_length=150)
    # Signing secret issued by the store platform (Shopify admin webhooks, YouCan).
    webhook_secret: str | None = Field(default=None, min_length=16, max_length=255)

    @field_validator("external_store_id", "display_name")
    @classmethod
    def strip_strings(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("must not be blank")
        return value

    @field_validator("webhook_secret")
    @classmethod
    def strip_secret(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        return value or None


class IntegrationSecretUpdate(BaseModel):
    webhook_secret: str = Field(min_length=16, max_length=255)

    @field_validator("webhook_secret")
    @classmethod
    def strip_secret(cls, value: str) -> str:
        value = value.strip()
        if len(value) < 16:
            raise ValueError("signing secret is too short")
        return value


class IntegrationResponse(BaseModel):
    id: UUID
    store_id: UUID
    platform: str
    external_store_id: str
    display_name: str
    is_active: bool
    webhook_url: str
    created_at: datetime
    last_event_at: datetime | None = None
    signing_secret_configured: bool = True


def _secret_configured(item: StoreIntegration) -> bool:
    try:
        return not decrypt_webhook_secret(item.webhook_secret_encrypted).startswith(UNSET_SECRET_PREFIX)
    except HTTPException:
        return False


def _response(item: StoreIntegration, base_url: str = "") -> IntegrationResponse:
    webhook_url = f"{base_url.rstrip('/')}/api/v1/integrations/webhooks/{item.platform}/{item.id}"
    return IntegrationResponse(
        id=item.id,
        store_id=item.store_id,
        platform=item.platform,
        external_store_id=item.external_store_id,
        display_name=item.display_name,
        is_active=item.is_active,
        webhook_url=webhook_url,
        created_at=item.created_at,
        last_event_at=item.last_event_at,
        signing_secret_configured=_secret_configured(item),
    )


@router.get("/connections", response_model=list[IntegrationResponse])
def list_connections(
    request: Request,
    db: Session = Depends(get_database),
    current: ApiKey = Depends(require_api_scope("keys:manage")),
):
    items = (
        db.query(StoreIntegration)
        .filter(
            StoreIntegration.merchant_id == current.merchant_id,
            *(
                [StoreIntegration.store_id == current.store_id]
                if current.store_id is not None
                else []
            ),
        )
        .order_by(StoreIntegration.created_at.desc())
        .all()
    )
    return [_response(item, public_base_url(request)) for item in items]


@router.post("/connections", status_code=201)
def create_connection(
    data: IntegrationCreate,
    request: Request,
    db: Session = Depends(get_database),
    current: ApiKey = Depends(require_api_scope("keys:manage")),
):
    if data.platform not in SUPPORTED_PLATFORMS:
        raise HTTPException(422, "Unsupported platform. Supported platforms: omniterra, shopify, woocommerce, youcan, ayor, custom")
    _ensure_store_scope(current, data.store_id)
    external_store_id = data.external_store_id
    if data.platform == "shopify":
        # Shopify identifies the shop by its permanent *.myshopify.com domain (X-Shopify-Shop-Domain),
        # never by a custom storefront domain.
        external_store_id = external_store_id.lower().removeprefix("https://").removeprefix("http://").strip("/")
        if not SHOPIFY_DOMAIN.fullmatch(external_store_id):
            raise HTTPException(422, "Enter the store's permanent Shopify domain, e.g. your-store.myshopify.com")
    elif data.platform == "ayor":
        from app.services.ayor_payload import normalize_shop_ref
        external_store_id = normalize_shop_ref(external_store_id)
        if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,99}", external_store_id):
            raise HTTPException(422, "Enter the Ayor shop subdomain or shop ID, e.g. my-shop")
    if data.platform not in PROVIDER_SIGNED_PLATFORMS and data.webhook_secret:
        raise HTTPException(422, "This platform uses a signing secret generated by ORDIUM; do not send one")
    store = db.query(Store).filter(
        Store.id == data.store_id,
        Store.merchant_id == current.merchant_id,
        Store.is_active.is_(True),
    ).first()
    if store is None:
        raise HTTPException(404, "Active store not found for this merchant")
    from app.services.entitlements import require_connection_slot
    require_connection_slot(db, current.merchant)

    existing = db.query(StoreIntegration).filter(
        StoreIntegration.platform == data.platform,
        StoreIntegration.external_store_id == external_store_id,
    ).first()
    if existing is not None:
        raise HTTPException(409, "This external store is already connected")

    provider_secret = data.webhook_secret if data.platform in PROVIDER_SIGNED_PLATFORMS else None
    if provider_secret:
        secret = provider_secret
    elif data.platform == "shopify":
        # Shopify issues the signing secret only after its webhook exists; the merchant adds it next.
        secret = UNSET_SECRET_PREFIX + secrets.token_urlsafe(32)
    else:
        secret = secrets.token_urlsafe(32)
    item = StoreIntegration(
        merchant_id=current.merchant_id,
        store_id=store.id,
        platform=data.platform,
        external_store_id=external_store_id,
        display_name=data.display_name,
        webhook_secret_encrypted=encrypt_webhook_secret(secret),
        is_active=True,
    )
    db.add(item)
    db.flush()
    AuditService(db).record(
        action="store_integration.created",
        resource_type="store_integration",
        resource_id=item.id,
        merchant_id=current.merchant_id,
        api_key_id=current.id,
        environment=current.environment,
        request_id=getattr(request.state, "request_id", None),
    )
    notify(db, merchant_id=current.merchant_id, environment=current.environment, store_id=item.store_id,
           kind="integration.connected", severity="success", title="Store connected",
           message=f"{item.display_name} ({item.platform}) is connected; new orders will arrive automatically.",
           resource_type="store_integration", resource_id=item.id,
           metadata={"platform": item.platform, "display_name": item.display_name})
    db.commit()
    db.refresh(item)
    created = _response(item, public_base_url(request)).model_dump(mode="json")
    if item.platform in URL_TOKEN_PLATFORMS:
        # The token is the credential; like a generated secret it is shown only once.
        created["webhook_url"] = f"{created['webhook_url']}/{secret}"
    return {
        **created,
        # Never echo a secret the merchant supplied; only return one ORDIUM generated for them.
        "webhook_secret": None if provider_secret or data.platform == "shopify" else secret,
        "webhook_secret_note": (
            "ORDIUM verifies deliveries with the signing secret issued by the store platform."
            if provider_secret or data.platform == "shopify"
            else "Copy the webhook_url now: its final path segment is the secret token and is never returned again."
            if item.platform in URL_TOKEN_PLATFORMS
            else "Copy the webhook_secret now. It is never returned again."
        ),
    }


@router.patch("/connections/{integration_id}", response_model=IntegrationResponse)
def set_connection_active(
    integration_id: UUID,
    request: Request,
    active: bool | None = None,
    secret_update: IntegrationSecretUpdate | None = Body(default=None),
    db: Session = Depends(get_database),
    current: ApiKey = Depends(require_api_scope("keys:manage")),
):
    if active is None and secret_update is None:
        raise HTTPException(422, "Nothing to update")
    item = db.query(StoreIntegration).filter(
        StoreIntegration.id == integration_id,
        StoreIntegration.merchant_id == current.merchant_id,
        *(
            [StoreIntegration.store_id == current.store_id]
            if current.store_id is not None
            else []
        ),
    ).first()
    if item is None:
        raise HTTPException(404, "Integration not found")
    if secret_update is not None:
        if item.platform not in PROVIDER_SIGNED_PLATFORMS:
            raise HTTPException(422, "This platform uses the signing secret generated by ORDIUM")
        item.webhook_secret_encrypted = encrypt_webhook_secret(secret_update.webhook_secret)
    if active is not None:
        if active and not item.is_active:
            from app.services.entitlements import require_connection_slot
            require_connection_slot(db, current.merchant)
        item.is_active = active
    AuditService(db).record(
        action="store_integration.secret_updated" if secret_update is not None else "store_integration.updated",
        resource_type="store_integration",
        resource_id=item.id,
        merchant_id=current.merchant_id,
        api_key_id=current.id,
        environment=current.environment,
        request_id=getattr(request.state, "request_id", None),
    )
    if secret_update is not None:
        notify(db, merchant_id=current.merchant_id, environment=current.environment, store_id=item.store_id,
               kind="integration.secret_updated", severity="info", title="Store signing secret updated",
               message=f"The signing secret for {item.display_name} ({item.platform}) was changed.",
               resource_type="store_integration", resource_id=item.id,
               metadata={"platform": item.platform, "display_name": item.display_name})
    if active is not None:
        notify(db, merchant_id=current.merchant_id, environment=current.environment, store_id=item.store_id,
               kind="integration.enabled" if active else "integration.disabled", severity="info" if active else "warning", title="Store connection updated",
               message=f"{item.display_name} ({item.platform}) was {'enabled' if active else 'paused'}.",
               resource_type="store_integration", resource_id=item.id,
               metadata={"platform": item.platform, "display_name": item.display_name})
    db.commit()
    db.refresh(item)
    return _response(item, public_base_url(request))


@router.post("/connections/{integration_id}/rotate-webhook-token")
def rotate_webhook_token(
    integration_id: UUID,
    request: Request,
    db: Session = Depends(get_database),
    current: ApiKey = Depends(require_api_scope("keys:manage")),
):
    """Rotate an Ayor URL token and reveal the replacement URL exactly once."""
    item = db.query(StoreIntegration).filter(
        StoreIntegration.id == integration_id,
        StoreIntegration.merchant_id == current.merchant_id,
        *(
            [StoreIntegration.store_id == current.store_id]
            if current.store_id is not None
            else []
        ),
    ).first()
    if item is None:
        raise HTTPException(404, "Integration not found")
    if item.platform not in URL_TOKEN_PLATFORMS:
        raise HTTPException(422, "This integration does not use a URL token")

    token = secrets.token_urlsafe(32)
    item.webhook_secret_encrypted = encrypt_webhook_secret(token)
    AuditService(db).record(
        action="store_integration.webhook_token_rotated",
        resource_type="store_integration",
        resource_id=item.id,
        merchant_id=current.merchant_id,
        api_key_id=current.id,
        environment=current.environment,
        request_id=getattr(request.state, "request_id", None),
    )
    notify(
        db,
        merchant_id=current.merchant_id,
        environment=current.environment,
        store_id=item.store_id,
        kind="integration.secret_updated",
        severity="warning",
        title="Store webhook token rotated",
        message=f"The webhook URL for {item.display_name} ({item.platform}) was rotated. Update it in Ayor.",
        resource_type="store_integration",
        resource_id=item.id,
        metadata={"platform": item.platform, "display_name": item.display_name},
    )
    db.commit()
    base_url = _response(item, public_base_url(request)).webhook_url
    return {
        "integration_id": str(item.id),
        "webhook_url": f"{base_url}/{token}",
        "webhook_secret_note": "Replace the previous webhook URL in Ayor now. The old token is invalid and this URL is shown only once.",
    }


@router.delete("/connections/{integration_id}", status_code=204)
def delete_connection(
    integration_id: UUID,
    request: Request,
    db: Session = Depends(get_database),
    current: ApiKey = Depends(require_api_scope("keys:manage")),
):
    item = db.query(StoreIntegration).filter(
        StoreIntegration.id == integration_id,
        StoreIntegration.merchant_id == current.merchant_id,
        *(
            [StoreIntegration.store_id == current.store_id]
            if current.store_id is not None
            else []
        ),
    ).first()
    if item is None:
        raise HTTPException(404, "Integration not found")
    AuditService(db).record(
        action="store_integration.deleted",
        resource_type="store_integration",
        resource_id=item.id,
        merchant_id=current.merchant_id,
        api_key_id=current.id,
        environment=current.environment,
        request_id=getattr(request.state, "request_id", None),
    )
    notify(db, merchant_id=current.merchant_id, environment=current.environment, store_id=item.store_id,
           kind="integration.disconnected", severity="warning", title="Store disconnected",
           message=f"{item.display_name} ({item.platform}) was disconnected; its orders will no longer be received.",
           resource_type="store_integration", resource_id=item.id,
           metadata={"platform": item.platform, "display_name": item.display_name})
    db.delete(item)
    db.commit()
    return Response(status_code=204)


@router.post("/webhooks/{platform}/{integration_id}")
async def receive_store_webhook(
    platform: str,
    integration_id: UUID,
    request: Request,
    db: Session = Depends(get_database),
):
    return await _receive_store_webhook(platform, integration_id, request, db, url_token=None)


@router.post("/webhooks/ayor/{integration_id}/{url_token}")
async def receive_ayor_store_webhook(
    integration_id: UUID,
    url_token: str,
    request: Request,
    db: Session = Depends(get_database),
):
    return await _receive_store_webhook("ayor", integration_id, request, db, url_token=url_token)


async def _receive_store_webhook(
    platform: str,
    integration_id: UUID,
    request: Request,
    db: Session,
    url_token: str | None,
):
    """Shared receiver; each integration has an isolated signing secret and tenant mapping."""
    if platform not in SUPPORTED_PLATFORMS:
        raise HTTPException(404, "Unsupported integration platform")
    integration = db.query(StoreIntegration).filter(
        StoreIntegration.id == integration_id,
        StoreIntegration.platform == platform,
        StoreIntegration.is_active.is_(True),
    ).first()
    if integration is None:
        raise HTTPException(404, "Active integration not found")
    # A suspended merchant gets no new orders from its stores (API keys are refused too).
    if db.query(Merchant.status).filter(Merchant.id == integration.merchant_id).scalar() == MerchantStatus.SUSPENDED:
        raise HTTPException(403, "Merchant account is suspended")

    raw_body = await request.body()
    if len(raw_body) > settings.max_request_body_bytes:
        raise HTTPException(413, "Webhook body too large")

    # WooCommerce validates a new webhook with a form-encoded "webhook_id=<n>" ping.
    # Acknowledge it without side effects so WooCommerce does not count a failed delivery.
    if platform == "woocommerce" and raw_body.startswith(b"webhook_id="):
        return {"accepted": True, "ping": True}

    # Each connection stores its own secret: generated by ORDIUM, or issued by the platform
    # (Shopify admin webhooks, YouCan). Shopify app webhooks may also use the app-level secret.
    stored_secret = decrypt_webhook_secret(integration.webhook_secret_encrypted)
    secrets_to_try = [] if stored_secret.startswith(UNSET_SECRET_PREFIX) else [stored_secret]
    if platform == "shopify" and settings.shopify_webhook_secret:
        secrets_to_try.append(settings.shopify_webhook_secret)
    signature_headers = {
        "omniterra": ("X-Omniterra-Hmac-Sha256", "X-NDC-Hmac-Sha256", "X-Shopify-Hmac-Sha256"),
        "shopify": ("X-Shopify-Hmac-Sha256",),
        "woocommerce": ("X-WC-Webhook-Signature",),
        "youcan": ("X-YouCan-Hmac-Sha256", "X-YouCan-Signature"),
        "ayor": ("X-Ayor-Signature", "X-Ayor-Hmac-Sha256", "X-Signature"),
        # Generic/custom stores use the raw-body HMAC contract documented in README.
        "custom": ("X-ORDIUM-Signature",),
    }[platform]
    signature = next((request.headers.get(name) for name in signature_headers if request.headers.get(name)), None)
    if not secrets_to_try:
        raise HTTPException(401, "This store connection has no signing secret yet; add it in the ORDIUM dashboard")
    if platform in URL_TOKEN_PLATFORMS and not signature:
        # Prefer the path token used by current Ayor subscriptions. Keep query-token
        # support temporarily so existing subscriptions continue delivering during migration.
        supplied_token = url_token if url_token is not None else request.query_params.get("token")
        if not _url_token_matches(supplied_token, secrets_to_try):
            raise HTTPException(401, "Invalid store webhook token")
    elif not any(_verify_signature(raw_body, signature, candidate) for candidate in secrets_to_try):
        raise HTTPException(401, "Invalid store webhook signature")

    # Shopify app webhooks use an app-level secret, shared across shops.
    # Bind the signed delivery to the shop registered on this connection.
    if platform == "shopify":
        if not _shopify_domain_matches(
            integration.external_store_id,
            request.headers.get("X-Shopify-Shop-Domain"),
        ):
            raise HTTPException(403, "Shopify webhook domain does not match this integration")

    try:
        payload = json.loads(raw_body)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise HTTPException(400, "Invalid webhook JSON payload") from exc
    if not isinstance(payload, dict):
        raise HTTPException(400, "Invalid webhook payload")

    if platform == "ayor":
        return await _receive_ayor(db, integration, payload, raw_body)

    topic = (
        payload.get("event") or payload.get("topic") or payload.get("type")
        or request.headers.get("X-Omniterra-Topic")
        or request.headers.get("X-NDC-Topic")
        or request.headers.get("X-Shopify-Topic")
        or request.headers.get("X-WC-Webhook-Topic")
        or request.headers.get("X-YouCan-Topic")
        or request.headers.get("X-YouCan-Event")
        or request.headers.get("X-ORDIUM-Topic")
        or ""
    ).strip().lower()
    allowed_topics = {
        "omniterra": {"order.created", "orders/create", "order_created"},
        "shopify": {"orders/create", "order.created", "order_created"},
        # WooCommerce natively emits "order.created" (X-WC-Webhook-Topic) and
        # "order_created" (legacy action payloads); the duplicate "order.created"
        # entry previously masked the missing "order_created" topic.
        "woocommerce": {"order.created", "order_created", "woocommerce_order_created"},
        "youcan": {"order.created", "order.create", "orders.create", "orders/create", "order_created"},
        "custom": {"order.created", "orders/create", "order_created"},
    }[platform]
    # From here the delivery is authenticated. Answer 2xx even when it cannot
    # become an order: WooCommerce disables a webhook after 5 failed
    # deliveries and Shopify removes it after repeated failures, which would
    # silently cut off every later order. Rejections are shown to the
    # merchant as alerts instead. Only transient server errors stay 5xx.
    order = payload.get("data") if isinstance(payload.get("data"), dict) else payload.get("order")
    if not isinstance(order, dict):
        order = payload
    if _is_store_cancellation(platform, topic, order):
        return await run_in_threadpool(_cancel_store_order, db, integration, order)
    if topic not in allowed_topics:
        return {"accepted": True, "ignored": True, "reason": "unsupported_topic"}
    return await _ingest_store_order(db, integration, platform, request.headers, payload, order, raw_body)


# Store-side cancellations. Without them an order cancelled in Shopify/WooCommerce/YouCan
# stayed open in ORDIUM and could still be confirmed and shipped.
CANCEL_TOPICS = {
    "omniterra": {"orders/cancelled", "order.cancelled", "order_cancelled"},
    "shopify": {"orders/cancelled", "order.cancelled", "order_cancelled"},
    "woocommerce": {"order.cancelled", "order_cancelled"},
    "youcan": {"order.cancelled", "order.canceled", "orders.cancelled", "orders/cancelled", "order_cancelled"},
    "custom": {"order.cancelled", "order.canceled", "orders/cancelled", "order_cancelled"},
}
# Platforms that only send "order updated": a cancelled status inside it is a cancellation.
UPDATE_TOPICS = {"order.updated", "orders/updated", "order_updated", "woocommerce_order_updated",
                 "order.update", "orders.update", "orders/update"}
CANCELLED_STATUSES = {"cancelled", "canceled", "refunded", "failed", "trash", "annule", "annulé"}


def _is_store_cancellation(platform: str, topic: str, order: dict) -> bool:
    if topic in CANCEL_TOPICS.get(platform, set()):
        return True
    if topic in UPDATE_TOPICS:
        status = str(order.get("status") or order.get("financial_status") or "").strip().lower()
        return status in CANCELLED_STATUSES or bool(order.get("cancelled_at"))
    return False


def _cancel_store_order(db: Session, integration: StoreIntegration, order_payload: dict) -> dict:
    """Close the ORDIUM order the store cancelled, and stop its parcel if it has not left."""
    from app.models.order import Order
    from app.models.shipment import Shipment
    from app.models.store_order_backlog import StoreOrderBacklog
    from app.services.notification_service import notify
    from app.services.outcome_service import OutcomeExists, record_outcome
    from app.services.store_delivery_service import resolve_backlog

    external_id = order_payload.get("id") or order_payload.get("order_id") or order_payload.get("name")
    if external_id is None:
        return {"accepted": True, "ignored": True, "reason": "missing_order_id"}
    external_id = str(external_id)
    order = db.query(Order).filter(
        Order.merchant_id == integration.merchant_id,
        Order.store_id == integration.store_id,
        Order.environment == "live",
        Order.external_order_id == external_id,
    ).first()
    if order is None:
        # Still waiting for quota: it must not become an order later.
        waiting = db.query(StoreOrderBacklog).filter(
            StoreOrderBacklog.merchant_id == integration.merchant_id,
            StoreOrderBacklog.store_id == integration.store_id,
            StoreOrderBacklog.external_order_id == external_id,
            StoreOrderBacklog.resolved_at.is_(None),
        ).all()
        for item in waiting:
            resolve_backlog(item, "cancelled")
        db.commit()
        return {"accepted": True, "cancelled": bool(waiting), "reason": None if waiting else "order_not_found"}
    if order.status.value in ("cancelled", "returned", "delivered"):
        return {"accepted": True, "ignored": True, "reason": f"order_{order.status.value}"}
    try:
        record_outcome(db, order, "cancelled", source="store", reason="store_cancelled")
    except OutcomeExists:
        return {"accepted": True, "ignored": True, "reason": "outcome_exists"}
    db.flush()
    # on_cancelled stops a parcel still at the merchant or only registered at the carrier;
    # one already picked up keeps moving and the merchant must recall it.
    moving = db.query(Shipment).filter(
        Shipment.order_id == order.id,
        Shipment.status.in_(("picked_up", "in_transit", "out_for_delivery", "delivery_attempt_failed")),
    ).first()
    meta = {"order_id": str(order.id), "external_order_id": order.external_order_id,
            "platform": integration.platform, "tracking_number": moving.tracking_number if moving else None}
    if moving is not None:
        notify(db, merchant_id=order.merchant_id, store_id=order.store_id, environment="live",
               kind="integration.order_cancelled_shipped", severity="warning",
               title="Cancelled order already shipped",
               message=f"Order {order.external_order_id} was cancelled in your store, but its parcel "
                       f"({moving.tracking_number}) is already with the carrier. Ask the carrier to return it.",
               resource_type="order", resource_id=order.id, metadata=meta, dedupe=True)
    else:
        notify(db, merchant_id=order.merchant_id, store_id=order.store_id, environment="live",
               kind="integration.order_cancelled", severity="info",
               title="Order cancelled in your store",
               message=f"Order {order.external_order_id} was cancelled in your store; ORDIUM closed it and it will not ship.",
               resource_type="order", resource_id=order.id, metadata=meta, dedupe=True)
    db.commit()
    return {"accepted": True, "cancelled": True, "order_id": str(order.id)}


def _url_token_matches(supplied: str | None, secrets_to_try: list[str]) -> bool:
    if not supplied:
        return False
    return any(hmac.compare_digest(supplied.strip(), candidate) for candidate in secrets_to_try)


async def _receive_ayor(db: Session, integration: StoreIntegration, body: dict, raw_body: bytes):
    """Ayor (Pub/Sub push): unwrap the event, bind it to the connected shop, ingest order.created."""
    from app.services import ayor_payload

    try:
        event = ayor_payload.unwrap_delivery(body)
    except ayor_payload.AyorPayloadError as exc:
        # Authenticated but unreadable: acknowledge so Pub/Sub does not retry, and alert the merchant.
        return handle_unprocessable_delivery(
            db, merchant_id=integration.merchant_id, store_id=integration.store_id, platform="ayor",
            source_name=integration.display_name, external_order_id=None,
            event_id=hashlib.sha256(raw_body).hexdigest(), reason=str(exc), payload=None,
        )
    # Ayor V1 delivers order.created and order.updated. Only a new order enters ORDIUM;
    # updates are acknowledged so they are not retried into the dead-letter queue.
    if ayor_payload.event_type(event) not in {"order.created", "order_created"}:
        return {"accepted": True, "ignored": True, "reason": "unsupported_topic"}
    data = event.get("data") if isinstance(event.get("data"), dict) else {}
    order = ayor_payload.to_store_order(data)
    shop_refs = ayor_payload.event_shop_refs(event)
    if shop_refs and integration.external_store_id.lower() not in shop_refs:
        return handle_unprocessable_delivery(
            db, merchant_id=integration.merchant_id, store_id=integration.store_id, platform="ayor",
            source_name=integration.display_name, external_order_id=str(order.get("id") or "") or None,
            event_id=f"ayor:{integration.id}:shop-mismatch:{order.get('id') or hashlib.sha256(raw_body).hexdigest()}",
            reason="The order comes from an Ayor shop other than the one set on this connection",
            payload=order,
        )
    return await _ingest_store_order(db, integration, "ayor", {}, event, order, raw_body)


async def _ingest_store_order(
    db: Session,
    integration: StoreIntegration,
    platform: str,
    headers: Mapping[str, str],
    payload: dict,
    order: dict,
    raw_body: bytes,
):
    external_order_id = order.get("id") or order.get("order_id") or order.get("name")
    if external_order_id is None:
        return handle_unprocessable_delivery(
            db, merchant_id=integration.merchant_id, store_id=integration.store_id, platform=platform,
            source_name=integration.display_name, external_order_id=None,
            event_id=hashlib.sha256(raw_body).hexdigest(),
            reason="Webhook payload is missing the external order ID", payload=None,
        )

    from app.api.v1.integrations import _ingest
    stable_event_id = _stable_event_id(platform, headers, payload, str(external_order_id))
    ingest_event_id = f"{platform}:{integration.id}:{stable_event_id}"
    # _ingest owns a separate DB session for order creation; this session only tracks connection metadata.
    try:
        # _ingest is blocking (database + network-intelligence lookups); run it off the event loop
        # so one store delivery cannot stall every other API request.
        result = await run_in_threadpool(
            _ingest,
            order,
            integration.merchant_id,
            integration.store_id,
            ingest_event_id,
        )
    except HTTPException as exc:
        # Record why a signed delivery was rejected; details name fields only, never customer data.
        logger.warning(
            "store webhook rejected platform=%s integration=%s status=%s reason=%s",
            platform, integration.id, exc.status_code, exc.detail,
        )
        if exc.status_code >= 500:
            raise
        return handle_unprocessable_delivery(
            db, merchant_id=integration.merchant_id, store_id=integration.store_id, platform=platform,
            source_name=integration.display_name, external_order_id=str(external_order_id),
            event_id=ingest_event_id, reason=str(exc.detail), payload=order,
        )
    # "Last order received" in the dashboard: only for an ingested order.
    integration.last_event_at = datetime.now(timezone.utc)
    db.commit()
    return result

