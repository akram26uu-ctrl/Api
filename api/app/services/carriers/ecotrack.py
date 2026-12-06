"""Ecotrack: the delivery platform many Algerian couriers run on.

Built from the official reference, "ECOTRACK API"
(https://documenter.getpostman.com/view/14517169/Tz5je15g):

- Every courier has its own address with the same ``/api/v1`` API. ORDIUM keeps the
  addresses of the couriers it works with in ``ecotrack_companies.py``.
- The only credential is the API token the merchant generates in their own account at the
  courier, sent as ``Authorization: Bearer <token>``.
- ``validate/token`` answers VALID_TOKEN, INVALID_TOKEN or TOKEN_NOT_ALLOWED (public API
  switched off for that account).
- Single-order endpoints take query parameters, never a JSON body.
- Business errors come back as HTTP 200 ``{"success": false, "error": <code>}``; field
  errors as HTTP 422 ``{"errors": {...}}``.
- No webhooks: tracking is polled, up to 100 parcels per request (``get/orders/status``).
- Limits: 50 requests a minute, 1 500 an hour, 15 000 a day, per user or IP address.
"""
from __future__ import annotations

import logging
import re
import unicodedata
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import httpx

from app.services.carriers.base import (
    Capabilities,
    CarrierApiDisabled,
    CarrierAuthError,
    CarrierDetails,
    CarrierShipmentResult,
    CarrierUnavailable,
    CarrierValidationError,
    ShipmentRequest,
    StockInfo,
    TrackingEvent,
    WarehouseInfo,
)

# httpx logs full request URLs at INFO, and validate/token carries the token in the URL.
logging.getLogger("httpx").setLevel(logging.WARNING)

TIMEOUT = httpx.Timeout(20.0, connect=10.0)
# Algeria (no DST); Ecotrack activity rows carry local date and time without a zone.
ALGIERS = timezone(timedelta(hours=1))
BULK_TRACKING_LIMIT = 100

# "activity" keys of get/tracking/info, as listed in the reference. Anything else
# (e.g. notification_on_order, a remark) is not a movement and is skipped.
ACTIVITY_MAP: dict[str, str] = {
    "order_information_received_by_carrier": "accepted",
    "picked": "picked_up",
    "accepted_by_carrier": "in_transit",
    "dispatched_to_driver": "out_for_delivery",
    "attempt_delivery": "delivery_attempt_failed",
    "return_asked": "returning",
    "return_in_transit": "returning",
    "return_received": "returned",
    "livred": "delivered",
    "encaissed": "delivered",
    "payed": "delivered",
}

# Current-status keys of get/orders/status, as listed in the reference.
STATUS_MAP: dict[str, str] = {
    "prete_a_expedier": "accepted",
    "en_ramassage": "accepted",
    "en_preparation_stock": "accepted",
    "vers_hub": "picked_up",
    "en_hub": "in_transit",
    "vers_wilaya": "in_transit",
    "en_preparation": "in_transit",
    "en_livraison": "out_for_delivery",
    "suspendu": "delivery_attempt_failed",
    "livre_non_encaisse": "delivered",
    "encaisse_non_paye": "delivered",
    "paiements_prets": "delivered",
    "paye_et_archive": "delivered",
    "retour_chez_livreur": "returning",
    "retour_transit_entrepot": "returning",
    "retour_en_traitement": "returning",
    "retour_recu": "returned",
    "retour_archive": "returned",
    "annule": "cancelled",
}

# Money stage of a delivered parcel, from current-status (get/orders/status) and activity keys.
PAYMENT_STAGE: dict[str, str] = {
    "livre_non_encaisse": "delivered", "livred": "delivered",
    "encaisse_non_paye": "collected", "encaissed": "collected",
    "paiements_prets": "payout_ready",
    "paye_et_archive": "paid", "payed": "paid",
}

_BUSINESS_ERRORS = {
    10001: "The parcel is already shipped at the courier and can no longer be changed",
    10002: "The courier does not deliver to this wilaya",
    10003: "A return cannot be requested for this parcel",
}


def _status_key(value) -> str:
    """'Payé_et_archivé' -> 'paye_et_archive' (some answers carry accents)."""
    text = unicodedata.normalize("NFKD", str(value or "")).encode("ascii", "ignore").decode("ascii")
    return text.strip().lower()


def _rows(payload) -> list[dict]:
    """Rows of a list or of an index-keyed object; the reference shows both for the same endpoint."""
    if isinstance(payload, list):
        return [row for row in payload if isinstance(row, dict)]
    if isinstance(payload, dict):
        return [row for row in payload.values() if isinstance(row, dict)]
    return []


_OTHER_FEES = ("Frais de poids", "Frais de stockage", "Frais de sms", "Commission de recouvrement",
               "Surfacturation de livraison", "Surfacturation de retour")


def _texts(value) -> list[str]:
    """Reasons come as a string, a list of strings or a list of objects with a text field."""
    items = value if isinstance(value, list) else [value] if value else []
    out = []
    for item in items:
        text = item if isinstance(item, str) else next(
            (str(item[k]) for k in ("reason", "remarque", "label", "name", "text") if isinstance(item, dict) and item.get(k)), "")
        if str(text).strip():
            out.append(str(text).strip()[:200])
    return out


def _money(value) -> Decimal | None:
    try:
        return Decimal(str(value)).quantize(Decimal("0.01")) if value not in (None, "") else None
    except (ArithmeticError, ValueError):
        return None


def _flag(value) -> bool:
    return str(value).strip().lower() in ("1", "true")


def _match_commune(wanted: str, rows: list[dict]) -> dict | None:
    """Courier communes are spelled the courier's way (usually French): match by the same
    Arabic/Latin skeletons ORDIUM uses for address checks, so 'بئر العاتر' meets 'Bir El Ater'."""
    from app.core.algeria_geo import _key, _spelling_key
    from app.core.text import fold

    wanted = (wanted or "").strip()
    if not wanted:
        return None
    for compare in (lambda text: fold(text).strip(), _spelling_key, _key):
        target = compare(wanted)
        if not target:
            continue
        for row in rows:
            name = str(row.get("nom") or "").strip()
            if name and compare(name) == target:
                return row
    return None


def _local_phone(phone: str) -> str:
    """Ecotrack wants 9 or 10 digits: '+213550123456' -> '0550123456'."""
    digits = re.sub(r"\D", "", phone or "")
    if digits.startswith("213") and len(digits) >= 12:
        digits = "0" + digits[3:]
    elif len(digits) == 9:
        digits = "0" + digits
    return digits


def _occurred_at(row: dict) -> datetime:
    text = f"{str(row.get('date') or '').strip()} {str(row.get('time') or '').strip() or '00:00:00'}"
    try:
        return datetime.strptime(text, "%Y-%m-%d %H:%M:%S").replace(tzinfo=ALGIERS).astimezone(timezone.utc)
    except ValueError:
        return datetime.now(timezone.utc)


# Ecotrack keeps merchants' goods in the courier's stock but its API exposes no warehouse or stock
# listing: ORDIUM models that stock as one warehouse per account, whose quantities the merchant
# enters. Orders allocated to it are sent with stock=1 so the courier prepares them from that stock.
STOCK_WAREHOUSE_ID = "ecotrack-stock"


class EcotrackCarrier:
    code = "ecotrack"
    capabilities = Capabilities(webhooks=False, warehouses=True, stop_desks=True, cancel=True)
    bulk_tracking_limit = BULK_TRACKING_LIMIT

    def __init__(self, credentials: dict, *, base_url: str, code: str = "ecotrack", name: str = "Ecotrack") -> None:
        self.code = code
        self.name = name
        self.base_url = base_url.rstrip("/")
        token = str((credentials or {}).get("api_token", "")).strip()
        if token.lower().startswith("bearer "):
            token = token[7:].strip()
        self.token = token
        self.auto_validate = bool((credentials or {}).get("auto_validate"))
        self._communes: dict[str, list[dict]] = {}

    # ---- HTTP -----------------------------------------------------------------
    def _send(self, method: str, path: str, params: dict | None = None) -> httpx.Response:
        if not self.token:
            raise CarrierAuthError(f"Enter your {self.name} API token to link this courier")
        try:
            with httpx.Client(timeout=TIMEOUT, follow_redirects=False) as client:
                response = client.request(
                    method, f"{self.base_url}/api/v1/{path}", params=params,
                    headers={"Authorization": f"Bearer {self.token}", "Accept": "application/json"},
                )
        except httpx.HTTPError as exc:
            raise CarrierUnavailable(f"{self.name} could not be reached: {exc.__class__.__name__}") from exc
        status = response.status_code
        if status == 429:
            wait = response.headers.get("Retry-After", "").strip()
            raise CarrierUnavailable(
                f"{self.name} request limit reached" + (f"; retry in {wait} seconds" if wait.isdigit() else "; retrying later"))
        if status >= 500:
            raise CarrierUnavailable(f"{self.name} server error {status}")
        if 300 <= status < 400:
            raise CarrierUnavailable(f"{self.name} answered with a redirect; its address in ORDIUM needs updating")
        return response

    def _call(self, method: str, path: str, params: dict | None = None):
        response = self._send(method, path, params)
        status = response.status_code
        if status in (401, 403):
            raise CarrierAuthError(f"{self.name} refused the API token")
        try:
            body = response.json()
        except ValueError:
            body = None
        if status >= 400:
            raise CarrierValidationError(self._rejection(body, status))
        if isinstance(body, dict) and body.get("success") is False:
            code = body.get("error")
            message = _BUSINESS_ERRORS.get(code if isinstance(code, int) else -1) or body.get("message") or f"error {code}"
            raise CarrierValidationError(f"{self.name}: {message}"[:300])
        return body

    def _rejection(self, body, status: int) -> str:
        if isinstance(body, dict):
            errors = body.get("errors")
            if isinstance(errors, dict) and errors:
                parts = []
                for field, messages in list(errors.items())[:4]:
                    text = messages[0] if isinstance(messages, list) and messages else messages
                    parts.append(f"{field}: {text}")
                return (f"{self.name} rejected the parcel: " + "; ".join(parts))[:300]
            if body.get("message"):
                return f"{self.name} rejected the request: {body['message']}"[:300]
        return f"{self.name} rejected the request (HTTP {status})"

    # ---- adapter contract -------------------------------------------------------
    def validate_credentials(self) -> None:
        response = self._send("GET", "validate/token", {"api_token": self.token})
        # Matched on the text: the reference shows this answer with single quotes (not strict JSON).
        answer = response.text.upper()
        if "TOKEN_NOT_ALLOWED" in answer:
            raise CarrierApiDisabled(
                f"API access is switched off for this {self.name} account; ask {self.name} to enable it")
        if "INVALID_TOKEN" in answer or response.status_code in (401, 403):
            raise CarrierAuthError(f"{self.name} refused the API token")
        if response.status_code == 200 and "VALID_TOKEN" in answer:
            return
        raise CarrierUnavailable(f"{self.name} did not confirm the token (HTTP {response.status_code})")

    def list_warehouses(self) -> list[WarehouseInfo]:
        return [WarehouseInfo(external_id=STOCK_WAREHOUSE_ID, name=f"Stock {self.name}", wilaya_code="", commune="")]

    def list_stock(self) -> list[StockInfo]:
        return []

    def _communes_of(self, wilaya_code: str) -> list[dict]:
        if wilaya_code not in self._communes:
            rows = _rows(self._call("GET", "get/communes", {"wilaya_id": int(wilaya_code)}))
            self._communes[wilaya_code] = [
                row for row in rows if str(row.get("wilaya_id", wilaya_code)).strip() == str(int(wilaya_code))
            ]
        return self._communes[wilaya_code]

    def build_order_params(self, req: ShipmentRequest) -> dict:
        from app.core.algeria_geo import resolve_wilaya

        recipient = req.recipient
        wilaya_code = resolve_wilaya(recipient.wilaya)
        if wilaya_code is None:
            raise CarrierValidationError(f"Unknown wilaya '{recipient.wilaya}'; fix it on the order before shipping")
        communes = self._communes_of(wilaya_code)
        commune = _match_commune(recipient.commune, communes)
        if commune is None:
            raise CarrierValidationError(
                f"{self.name} does not recognise the commune '{recipient.commune}' in wilaya {wilaya_code}; "
                "correct the commune spelling on the order"
            )
        stop_desk = req.delivery_type == "stop_desk"
        if stop_desk and not _flag(commune.get("has_stop_desk")):
            # The customer collects at a desk: when the wilaya has a single desk, that is the one.
            desks = [row for row in communes if _flag(row.get("has_stop_desk")) and _flag(row.get("is_active", 1))]
            if len(desks) != 1:
                names = ", ".join(str(row.get("nom")) for row in desks[:8])
                raise CarrierValidationError(
                    f"{self.name} has no stop desk in '{commune.get('nom')}'. "
                    + (f"Stop desks in this wilaya: {names}" if names else "It has no stop desk in this wilaya")
                )
            commune = desks[0]
        if not _flag(commune.get("is_active", 1)):
            raise CarrierValidationError(f"{self.name} does not deliver to the commune '{commune.get('nom')}'")
        commune_name = str(commune.get("nom")).strip()
        from_stock = req.warehouse_external_id == STOCK_WAREHOUSE_ID
        if from_stock:
            # Prepared from the courier's stock: product codes and quantities, paired by position.
            refs = [(line.carrier_ref or line.sku or "").strip() for line in req.lines]
            if not req.lines or not all(refs):
                raise CarrierValidationError(
                    f"A product in this order has no code at {self.name}; link the product to its {self.name} code")
            products = ",".join(refs)
            if len(products) > 255:
                raise CarrierValidationError(f"Too many products for one {self.name} stock order")
        else:
            products = ", ".join(
                f"{line.name} x{line.quantity}" if line.quantity > 1 else line.name for line in req.lines
            ) or "Commande"
        params = {
            "reference": req.idempotency_key[:255],
            "nom_client": f"{recipient.first_name} {recipient.last_name}".strip()[:255],
            "telephone": _local_phone(recipient.phone),
            "adresse": (recipient.address or commune_name)[:255],
            "commune": commune_name,
            "code_wilaya": int(wilaya_code),
            "montant": int(round(float(req.cod_amount))),
            "produit": products[:255],
            "type": 1,  # 1 = delivery
            "stop_desk": 1 if stop_desk else 0,
        }
        if from_stock:
            params["stock"] = 1
            params["quantite"] = ",".join(str(int(line.quantity)) for line in req.lines)
        return params

    def create_shipment(self, req: ShipmentRequest) -> CarrierShipmentResult:
        body = self._call("POST", "create/order", self.build_order_params(req))
        tracking = str(body.get("tracking") or "").strip() if isinstance(body, dict) else ""
        if not tracking:
            raise CarrierValidationError(f"{self.name} accepted the parcel but returned no tracking number")
        raw = {"ecotrack": True, "validated": False}
        if self.auto_validate:
            # Ship the parcel and ask for a pickup. On failure it stays "prête à expédier" at the
            # courier, where the merchant can still ship it from the courier dashboard.
            try:
                self._call("POST", "valid/order", {"tracking": tracking, "ask_collection": 1})
                raw["validated"] = True
            except (CarrierValidationError, CarrierUnavailable) as exc:
                raw["validate_error"] = str(exc)[:200]
        return CarrierShipmentResult(tracking, None, raw)

    def cancel_shipment(self, tracking: str) -> None:
        self._call("DELETE", "delete/order", {"tracking": tracking})

    def get_tracking(self, tracking: str) -> list[TrackingEvent]:
        body = self._call("GET", "get/tracking/info", {"tracking": tracking})
        activity = body.get("activity") if isinstance(body, dict) else None
        events: list[TrackingEvent] = []
        for row in activity if isinstance(activity, list) else []:
            if not isinstance(row, dict):
                continue
            raw_status = str(row.get("status") or "").strip()
            status = ACTIVITY_MAP.get(_status_key(raw_status))
            if status is None:
                continue
            location = row.get("scanLocation")
            events.append(TrackingEvent(
                status=status, raw_status=raw_status, location=str(location)[:200] if location else None,
                occurred_at=_occurred_at(row),
                dedupe_key=f"{tracking}:{raw_status}:{row.get('date')}:{row.get('time')}"[:255],
            ))
        events.sort(key=lambda event: event.occurred_at)
        return events

    def payment_stage(self, raw_status: str | None) -> str | None:
        return PAYMENT_STAGE.get(_status_key(raw_status)) if raw_status else None

    def get_details(self, tracking: str) -> CarrierDetails:
        """Fees and current status (get/orders), the dated activity with places (get/tracking/info)
        and the courier's remarks (get/maj): three requests, so callers throttle it."""
        delivery_fee = return_fee = raw_status = other_fees = driver_name = driver_phone = station = None
        reasons: list[str] = []
        orders = self._call("GET", "get/orders", {"tracking": tracking})
        rows = orders.get("data") if isinstance(orders, dict) else orders
        row = next((r for r in _rows(rows) if str(r.get("tracking") or "").strip() == tracking), None)
        if row is not None:
            delivery_fee, return_fee = _money(row.get("tarif_prestation")), _money(row.get("tarif_retour"))
            raw_status = str(row.get("status") or "").strip() or None
            fees = [_money(row.get(k)) for k in _OTHER_FEES]
            other_fees = sum((f for f in fees if f), Decimal("0.00")) if any(f is not None for f in fees) else None
            driver_name = str(row.get("driver_name") or "").strip()[:100] or None
            driver_phone = str(row.get("driver_phone") or "").strip()[:30] or None
            reasons += _texts(row.get("status_reason"))
        info = self._call("GET", "get/tracking/info", {"tracking": tracking})
        activity = info.get("activity") if isinstance(info, dict) else None
        if isinstance(info, dict):
            station = str(info.get("currentStation") or "").strip()[:100] or None
            reasons += [r for r in _texts(info.get("reasons")) if r not in reasons]
        timeline = [
            {"status": str(r.get("status") or "").strip()[:200], "location": (str(r["scanLocation"])[:200] if r.get("scanLocation") else None),
             "at": _occurred_at(r).isoformat()}
            for r in (activity if isinstance(activity, list) else []) if isinstance(r, dict) and r.get("status")
        ]
        timeline.sort(key=lambda r: r["at"])
        maj = self._call("GET", "get/maj", {"tracking": tracking})
        remarks = [
            {"text": str(r.get("remarque") or "").strip()[:255], "by": (str(r["livreur"])[:100] if r.get("livreur") else None),
             "station": (str(r["station"])[:100] if r.get("station") else None), "at": str(r.get("created_at") or "")[:40] or None}
            for r in _rows(maj.get("data") if isinstance(maj, dict) and "data" in maj else maj) if str(r.get("remarque") or "").strip()
        ]
        return CarrierDetails(delivery_fee=delivery_fee, return_fee=return_fee, raw_status=raw_status,
                              timeline=timeline[-50:], remarks=remarks[-20:], other_fees=other_fees,
                              driver_name=driver_name, driver_phone=driver_phone, station=station,
                              reasons=reasons[:10])

    def get_tracking_many(self, trackings: list[str]) -> dict[str, list[TrackingEvent]]:
        """Current status of up to 100 parcels in one request (the request limit is tight).

        Only the current status comes back, so each parcel yields at most one event, dated when
        ORDIUM first sees that status. Parcels the courier does not return yield no event."""
        wanted = list(dict.fromkeys(trackings))[:BULK_TRACKING_LIMIT]
        result: dict[str, list[TrackingEvent]] = {tracking: [] for tracking in wanted}
        if not wanted:
            return result
        body = self._call("GET", "get/orders/status", {
            "api_token": self.token, "trackings": ",".join(wanted), "status": "all"})
        data = body.get("data") if isinstance(body, dict) else None
        now = datetime.now(timezone.utc)
        for tracking, row in (data.items() if isinstance(data, dict) else []):
            if tracking not in result or not isinstance(row, dict):
                continue
            raw_status = str(row.get("status") or "").strip()
            status = STATUS_MAP.get(_status_key(raw_status))
            if status is None:
                continue
            result[tracking].append(TrackingEvent(
                status=status, raw_status=raw_status, location=None, occurred_at=now,
                dedupe_key=f"{tracking}:status:{_status_key(raw_status)}"[:255],
            ))
        return result

    def parse_webhook(self, headers: dict, body: bytes) -> list[tuple[str, TrackingEvent]]:
        raise CarrierValidationError("Ecotrack does not send webhooks; tracking is polled")

    def label_url(self, tracking: str) -> str | None:
        # Labels are PDF bytes behind the API token (get/order/label), not a shareable URL.
        return None
