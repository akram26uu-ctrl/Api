"""Ayor store webhooks (https://ayor.gitbook.io/ayor-docs, Webhooks V1).

Ayor pushes events through Google Pub/Sub: the HTTP body is a push envelope
whose ``message.data`` is the base64-encoded event
``{"event_id", "event_type", "user_id", "timestamp", "data": {order}}``.
The order uses Ayor's own shape (``client_info``, ``order_lines``,
``custom_fields``, ``is_stop_desk``); this module turns it into the generic
shape ``_normalize_order`` already understands.

Ayor does not document a signing scheme yet, so a connection is
authenticated by the secret token ORDIUM puts in the webhook URL
(the usual way to protect a Pub/Sub push endpoint). If Ayor sends an HMAC
header, the receiver verifies it with the same secret.
"""
from __future__ import annotations

import base64
import binascii
import json
import re

SIGNATURE_HEADERS = ("X-Ayor-Signature", "X-Ayor-Hmac-Sha256", "X-Signature")
# Words that mark a custom checkout field as the delivery address.
_ADDRESS_MARKERS = ("address", "adresse", "عنوان", "العنوان")


class AyorPayloadError(ValueError):
    """The body is not a readable Ayor delivery."""


def unwrap_delivery(body: dict) -> dict:
    """Return the Ayor event from a Pub/Sub push envelope.

    A body that is already a decoded event (``event_type`` at the top level)
    is accepted as is, so a direct HTTPS POST works too.
    """
    message = body.get("message")
    if isinstance(message, dict) and "data" in message:
        try:
            decoded = base64.b64decode(str(message["data"]), validate=True)
            event = json.loads(decoded)
        except (binascii.Error, ValueError, UnicodeDecodeError) as exc:
            raise AyorPayloadError("Ayor message data is not base64-encoded JSON") from exc
        if not isinstance(event, dict):
            raise AyorPayloadError("Ayor event is not an object")
        attributes = message.get("attributes") if isinstance(message.get("attributes"), dict) else {}
        # Attributes repeat the routing fields; fill any the event body leaves out.
        for key in ("event_id", "event_type", "shop_id", "user_id"):
            if not event.get(key) and attributes.get(key):
                event[key] = attributes[key]
        return event
    if body.get("event_type") or body.get("event"):
        return body
    raise AyorPayloadError("Body is neither a Pub/Sub push envelope nor an Ayor event")


def event_type(event: dict) -> str:
    return str(event.get("event_type") or event.get("event") or "").strip().lower()


def event_shop_refs(event: dict) -> set[str]:
    """Identifiers of the Ayor shop that sent the event (id and subdomain), lowercased."""
    data = event.get("data") if isinstance(event.get("data"), dict) else {}
    shop = data.get("shop_info") if isinstance(data.get("shop_info"), dict) else {}
    refs = {event.get("shop_id"), shop.get("shop_id"), shop.get("shop_subdomain")}
    return {str(ref).strip().lower() for ref in refs if ref not in (None, "")}


def normalize_shop_ref(value: str) -> str:
    """'https://my-shop.ayor.store/' -> 'my-shop'; a bare id or subdomain is kept."""
    text = value.strip().lower()
    text = re.sub(r"^https?://", "", text).strip("/")
    text = text.split("/", 1)[0]
    if "." in text:
        text = text.split(".", 1)[0]
    return text


def _custom_address(fields) -> str | None:
    if not isinstance(fields, list):
        return None
    for field in fields:
        if not isinstance(field, dict):
            continue
        label = f"{field.get('custom_title') or ''} {field.get('field_name') or ''}".lower()
        value = field.get("value")
        if any(marker in label for marker in _ADDRESS_MARKERS) and isinstance(value, str) and value.strip():
            return value.strip()
    return None


def to_store_order(order: dict) -> dict:
    """Map an Ayor order to the generic store-order shape used by ``_normalize_order``."""
    client = order.get("client_info") if isinstance(order.get("client_info"), dict) else {}
    city = client.get("city")
    address = _custom_address(order.get("custom_fields"))
    stop_desk = order.get("is_stop_desk") is True
    if not address:
        # Ayor landing pages often collect only wilaya and commune. The commune is the
        # most precise location available; a stop-desk delivery needs no street at all.
        address = city

    items = []
    for line in order.get("order_lines") or []:
        if not isinstance(line, dict):
            items.append(line)  # _normalize_order rejects it with a clear reason
            continue
        name = line.get("product_name")
        variant = line.get("variant_name")
        if name and variant:
            name = f"{name} - {variant}"
        unit_price = line.get("reduced_price") if line.get("reduced_price") not in (None, "") else line.get("unit_price")
        items.append({
            "name": name,
            "sku": line.get("sku"),
            "quantity": line.get("quantity", 1),
            "price": unit_price,
        })

    return {
        "id": order.get("order_id"),
        "currency": order.get("currency") or "DZD",
        "total_price": order.get("total_price"),
        "customer": {
            "full_name": client.get("full_name"),
            "phone": client.get("phone_number"),
        },
        "shipping_address": {
            "address": address,
            "city": city,
            "state": client.get("state"),
        },
        "line_items": items,
        "delivery_type": "stop_desk" if stop_desk else "home",
    }
