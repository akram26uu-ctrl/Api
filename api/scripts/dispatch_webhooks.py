"""Secure webhook dispatcher.

Run periodically from a worker/scheduler. It never follows redirects and
revalidates the destination immediately before delivery.
"""
from __future__ import annotations

import http.client
import json
import logging
import socket
import ssl
import time
from datetime import datetime, timedelta, timezone
from urllib.error import URLError
from urllib.parse import urlparse
from urllib.request import HTTPRedirectHandler

from sqlalchemy import or_, select

from app.db.database import SessionLocal
from app.models.webhook_delivery import WebhookDelivery
from app.services.notification_service import notify
from app.services.webhook_service import WebhookService

logger = logging.getLogger("ordium.webhooks")
MAX_ATTEMPTS = 8
PROCESSING_LEASE_SECONDS = 300
BACKOFF_BASE_SECONDS = 15
BACKOFF_MAX_SECONDS = 3600
FAILURE_ALERT_WINDOW = timedelta(hours=6)


class _NoRedirectHandler(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise RuntimeError("Webhook redirects are not allowed")


class _PinnedHTTPConnection(http.client.HTTPConnection):
    """HTTP connection that dials a pre-validated IP instead of re-resolving the host.

    The Host header still carries the original hostname, so virtual hosting works.
    """

    def __init__(self, host: str, pinned_ip: str, port: int | None = None, timeout: float = 10):
        super().__init__(host, port=port, timeout=timeout)
        self._pinned_ip = pinned_ip

    def connect(self):
        self.sock = socket.create_connection((self._pinned_ip, self.port), self.timeout)


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    """HTTPS connection to a pre-validated IP.

    TLS uses the original hostname for SNI and certificate hostname verification,
    with the default (verifying) context. Closes the DNS-rebinding window between
    validation and connect.
    """

    def __init__(self, host: str, pinned_ip: str, port: int | None = None, timeout: float = 10,
                 context: ssl.SSLContext | None = None):
        context = context or ssl.create_default_context()
        super().__init__(host, port=port, timeout=timeout, context=context)
        self._pinned_ip = pinned_ip
        self._tls_context = context

    def connect(self):
        raw = socket.create_connection((self._pinned_ip, self.port), self.timeout)
        try:
            self.sock = self._tls_context.wrap_socket(raw, server_hostname=self.host)
        except Exception:
            raw.close()
            raise


def _open_pinned(url: str, pinned_ip: str, body: bytes, headers: dict[str, str], timeout: float = 10) -> int:
    """POST to ``url`` over a connection pinned to ``pinned_ip``; returns the HTTP status.

    Redirects are never followed: a 3xx is returned as a non-2xx status, so a
    redirect target never receives the signed payload and never needs revalidation.
    """
    parsed = urlparse(url)
    host = parsed.hostname or ""
    path = parsed.path or "/"
    if parsed.query:
        path = f"{path}?{parsed.query}"
    if parsed.scheme == "https":
        conn: http.client.HTTPConnection = _PinnedHTTPSConnection(host, pinned_ip, port=parsed.port, timeout=timeout)
    elif parsed.scheme == "http":
        conn = _PinnedHTTPConnection(host, pinned_ip, port=parsed.port, timeout=timeout)
    else:
        raise ValueError("Invalid webhook URL")
    try:
        conn.request("POST", path, body=body, headers=headers)
        response = conn.getresponse()
        response.read(65536)
        return response.status
    finally:
        conn.close()


def _backoff(attempts: int) -> int:
    return min(BACKOFF_MAX_SECONDS, BACKOFF_BASE_SECONDS * (2 ** max(0, attempts - 1)))


def _claim_one(db):
    now = datetime.now(timezone.utc)
    stale = now - timedelta(seconds=PROCESSING_LEASE_SECONDS)
    stmt = select(WebhookDelivery).where(
        or_(
            (WebhookDelivery.status == "pending") &
            (or_(WebhookDelivery.next_attempt_at.is_(None), WebhookDelivery.next_attempt_at <= now)),
            (WebhookDelivery.status == "processing") &
            (WebhookDelivery.processing_started_at <= stale),
        )
    ).order_by(WebhookDelivery.created_at.asc()).limit(1)
    if db.bind.dialect.name == "postgresql":
        stmt = stmt.with_for_update(skip_locked=True)
    delivery = db.scalar(stmt)
    if delivery is None:
        return None
    delivery.status = "processing"
    delivery.processing_started_at = now
    db.commit()
    db.refresh(delivery)
    return delivery


def _deliver(delivery: WebhookDelivery) -> tuple[bool, str | None]:
    endpoint = delivery.endpoint
    # Resolve and validate once, then connect to exactly that address so a DNS
    # answer that changes between validation and connect cannot redirect us.
    pinned_ip = WebhookService(None).validate_delivery_target(endpoint.url)
    timestamp = int(time.time())
    signature = WebhookService(None).sign(endpoint, delivery.payload, timestamp)
    body = json.dumps(delivery.payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    headers = {
        "Content-Type": "application/json",
        "User-Agent": "ORDIUM-Webhook/1.0",
        "X-ORDIUM-Event": delivery.event_type,
        "X-ORDIUM-Event-ID": str(delivery.event_id),
        "X-ORDIUM-Delivery-ID": str(delivery.id),
        "X-ORDIUM-Signature": signature,
    }
    try:
        code = _open_pinned(endpoint.url, pinned_ip, body, headers, timeout=10)
    except (URLError, TimeoutError, OSError, http.client.HTTPException, RuntimeError, ValueError) as exc:
        return False, type(exc).__name__
    if 200 <= code < 300:
        return True, None
    return False, f"HTTP {code}"


def _notify_failed(db, delivery: WebhookDelivery, error: str | None) -> None:
    """One alert per endpoint every few hours, however many deliveries fail."""
    endpoint = delivery.endpoint
    if endpoint is None:
        return
    notify(db, merchant_id=endpoint.merchant_id, environment=endpoint.environment, store_id=endpoint.store_id,
           kind="webhook.delivery_failed", severity="error", title="Webhook deliveries are failing",
           message=f"{delivery.event_type} could not be delivered to {endpoint.url} after {delivery.attempts} attempts ({error or 'unknown error'}).",
           resource_type="webhook_endpoint", resource_id=endpoint.id,
           metadata={"url": endpoint.url, "event_type": delivery.event_type, "error": error, "attempts": delivery.attempts},
           dedupe=FAILURE_ALERT_WINDOW)


def dispatch_delivery(db, delivery_id) -> tuple[bool, str | None, int | None, float | None]:
    """Deliver one already-created webhook delivery and persist its result."""
    from uuid import UUID
    started = time.perf_counter()
    delivery = db.scalar(select(WebhookDelivery).where(WebhookDelivery.id == UUID(str(delivery_id))))
    if delivery is None:
        return False, "not_found", None, None
    delivery.status = "processing"
    delivery.processing_started_at = datetime.now(timezone.utc)
    delivery.attempts += 1
    db.flush()
    try:
        success, error = _deliver(delivery)
    except Exception as exc:
        success, error = False, type(exc).__name__
    duration_ms = round((time.perf_counter() - started) * 1000, 3)
    now = datetime.now(timezone.utc)
    if success:
        delivery.status = "delivered"
        delivery.delivered_at = now
        delivery.processing_started_at = None
        delivery.last_error = None
    else:
        delivery.status = "failed"
        delivery.processing_started_at = None
        delivery.last_error = error
    db.commit()
    return success, error, 200 if success else None, duration_ms


def dispatch_once() -> bool:
    db = SessionLocal()
    try:
        delivery = _claim_one(db)
        if delivery is None:
            return False
        delivery.attempts += 1
        # Required outbound security headers: X-ORDIUM-Event-ID, X-ORDIUM-Delivery-ID.
        # The claim phase sets status = "processing" before this delivery attempt.
        try:
            success, error = _deliver(delivery)
        except Exception as exc:
            logger.warning("Webhook delivery failed id=%s error_type=%s", delivery.id, type(exc).__name__)
            success, error = False, type(exc).__name__
        now = datetime.now(timezone.utc)
        if success:
            delivery.status = "delivered"
            delivery.delivered_at = now
            delivery.processing_started_at = None
            delivery.last_error = None
        elif delivery.attempts >= MAX_ATTEMPTS:
            delivery.status = "failed"
            delivery.processing_started_at = None
            delivery.last_error = error
            _notify_failed(db, delivery, error)
        else:
            delivery.status = "pending"
            delivery.processing_started_at = None
            delivery.next_attempt_at = now + timedelta(seconds=_backoff(delivery.attempts))
            delivery.last_error = error
        db.commit()
        return True
    finally:
        db.close()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    while dispatch_once():
        pass
