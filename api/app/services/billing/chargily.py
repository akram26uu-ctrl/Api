"""Minimal Chargily Pay V2 client (https://dev.chargily.com/pay-v2).

Auth: ``Authorization: Bearer <secret key>``; the base URL and the key decide
test or live mode. Webhooks are signed with HMAC-SHA256 of the raw body, keyed
with the same secret key, hex encoded in the ``signature`` header.
"""
from __future__ import annotations

import hashlib
import hmac
import logging
from dataclasses import dataclass
from urllib.parse import urlsplit, urlunsplit

import httpx

from app.core.config import settings

logger = logging.getLogger("ordium.billing.chargily")

PAYMENT_METHODS = ("edahabia", "cib")
LOCALES = ("ar", "fr", "en")


class ChargilyError(Exception):
    """Chargily could not create or return the checkout."""


@dataclass(frozen=True)
class Checkout:
    id: str
    status: str
    amount: int
    currency: str
    livemode: bool
    checkout_url: str | None
    fees: int | None
    metadata: dict
    raw: dict


def _livemode(value) -> bool:
    # The docs' sample events send livemode as the string "false".
    if isinstance(value, str):
        return value.strip().lower() == "true"
    return bool(value)


# Chargily's hosted payment page is HTTPS-only: the API hands back an http:// URL
# that 301-redirects to https://. Canonicalise it so https-only link guards accept it.
_CHARGILY_PAY_HOSTS = frozenset({"pay.chargily.dz", "pay.chargily.net", "pay.chargily.com"})


def normalize_checkout_url(url: str | None) -> str | None:
    if not isinstance(url, str):
        return url
    value = url.strip()
    parts = urlsplit(value)
    if parts.scheme == "http" and (parts.hostname or "").lower() in _CHARGILY_PAY_HOSTS:
        return urlunsplit(("https", parts.netloc, parts.path, parts.query, parts.fragment))
    return value


def parse_checkout(data: dict) -> Checkout:
    metadata = data.get("metadata")
    if isinstance(metadata, list):  # documented as "array" in one place
        merged: dict = {}
        for item in metadata:
            if isinstance(item, dict):
                merged.update(item)
        metadata = merged
    return Checkout(
        id=str(data.get("id") or ""),
        status=str(data.get("status") or ""),
        amount=int(data.get("amount") or 0),
        currency=str(data.get("currency") or "").lower(),
        livemode=_livemode(data.get("livemode")),
        checkout_url=normalize_checkout_url(data.get("checkout_url")),
        fees=int(data["fees"]) if data.get("fees") is not None else None,
        metadata=metadata if isinstance(metadata, dict) else {},
        raw=data,
    )


class ChargilyClient:
    def __init__(self, secret_key: str | None = None, base_url: str | None = None, timeout: float | None = None,
                 transport: httpx.BaseTransport | None = None):
        self.secret_key = secret_key if secret_key is not None else settings.chargily_secret_key
        self.base_url = (base_url or settings.chargily_api_base_url).rstrip("/")
        self.timeout = timeout or settings.chargily_timeout_seconds
        self.transport = transport

    def _client(self) -> httpx.Client:
        return httpx.Client(
            timeout=self.timeout, follow_redirects=False, transport=self.transport,
            headers={"Authorization": f"Bearer {self.secret_key}", "Accept": "application/json"},
        )

    def create_checkout(self, *, amount: int, success_url: str, failure_url: str, webhook_endpoint: str,
                        payment_method: str, locale: str, description: str, metadata: dict) -> Checkout:
        body = {
            "amount": int(amount),
            "currency": "dzd",
            "payment_method": payment_method,
            "success_url": success_url,
            "failure_url": failure_url,
            "webhook_endpoint": webhook_endpoint,
            "locale": locale,
            "description": description[:255],
            "metadata": metadata,
            "chargily_pay_fees_allocation": settings.chargily_fees_allocation,
        }
        try:
            with self._client() as client:
                response = client.post(f"{self.base_url}/checkouts", json=body)
        except httpx.HTTPError as exc:
            raise ChargilyError(f"network: {type(exc).__name__}") from exc
        if response.status_code >= 400:
            logger.warning("Chargily checkout create failed: HTTP %s %s", response.status_code, response.text[:300])
            raise ChargilyError(f"http {response.status_code}")
        try:
            checkout = parse_checkout(response.json())
        except (ValueError, TypeError) as exc:
            raise ChargilyError("invalid response") from exc
        if not checkout.id or not checkout.checkout_url:
            raise ChargilyError("response without id or checkout_url")
        return checkout

    def retrieve_checkout(self, checkout_id: str) -> Checkout:
        try:
            with self._client() as client:
                response = client.get(f"{self.base_url}/checkouts/{checkout_id}")
        except httpx.HTTPError as exc:
            raise ChargilyError(f"network: {type(exc).__name__}") from exc
        if response.status_code >= 400:
            raise ChargilyError(f"http {response.status_code}")
        try:
            return parse_checkout(response.json())
        except (ValueError, TypeError) as exc:
            raise ChargilyError("invalid response") from exc


def verify_signature(raw_body: bytes, signature: str | None, secret_key: str | None = None) -> bool:
    key = secret_key if secret_key is not None else settings.chargily_secret_key
    if not key or not signature:
        return False
    expected = hmac.new(key.encode(), raw_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature.strip().lower())
