from __future__ import annotations

import re
import unicodedata
from urllib.parse import quote, urlsplit

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlalchemy.orm import Session

from app.auth import get_current_session, _decrypt_dashboard_key
from app.core.config import settings
from app.core import permissions
from app.db import get_db

router = APIRouter(prefix="/dashboard", tags=["Dashboard Proxy"])

_ALLOWED = (
    re.compile(r"^/orders(?:/[0-9a-fA-F-]{36})?(?:/outcome|/confirmation-attempts)?$"),
    re.compile(r"^/orders/[0-9a-fA-F-]{36}/(?:claim|assignee)$"),
    re.compile(r"^/confirmation/queue(?:/next)?$"),
    re.compile(r"^/orders/export$"),
    re.compile(r"^/phone-lists(?:/lookup|/[0-9a-fA-F-]{36})?$"),
    re.compile(r"^/order-confirmations/(?:metrics|agents|cancel-reasons)$"),
    re.compile(r"^/analytics/report$"),
    re.compile(r"^/confirmation-settings$"),
    re.compile(r"^/metrics/(summary|risk-performance|risk-calibration|risk-attribution|risk-backtest|risk-quality)$"),
    re.compile(r"^/api-keys(?:/[0-9a-fA-F-]{36}/(?:revoke|rotate))?$"),
    re.compile(r"^/stores(?:/[0-9a-fA-F-]{36})?$") ,
    re.compile(r"^/webhooks(?:/[0-9a-fA-F-]{36}/(?:disable|test))?$"),
    re.compile(r"^/integrations/connections(?:/[0-9a-fA-F-]{36})?$"),
    re.compile(r"^/risk-profile$"),
    re.compile(r"^/usage$"),
    re.compile(r"^/billing/(?:catalog|checkout|payments(?:/[0-9a-fA-F-]{36})?)$"),
    re.compile(r"^/risk-features$"),
    re.compile(r"^/identity-graph$"),
    re.compile(r"^/notifications$"),
    re.compile(r"^/notifications/summary$"),
    re.compile(r"^/notifications/[0-9a-fA-F-]{36}/read$"),
    re.compile(r"^/notifications/read-all$"),
    re.compile(r"^/audit-logs$"),
    re.compile(r"^/shipping/carriers(?:/[0-9a-fA-F-]{36}(?:/(test|disable|warehouses))?)?$"),
    re.compile(r"^/shipping/routes(?:/[0-9a-fA-F-]{36})?$"),
    re.compile(r"^/shipping/settings$"),
    re.compile(r"^/shipping/shipments(?:/[0-9a-fA-F-]{36}(?:/(retry|cancel))?)?$"),
    re.compile(r"^/shipping/next-pickups$"),
    re.compile(r"^/shipping/pending(?:/[0-9a-fA-F-]{36}/(approve|reject|restore|archive|dispatch-from))?$"),
    re.compile(r"^/inventory/products(?:/[0-9a-fA-F-]{36}(?:/(links|stock))?)?$"),
    re.compile(r"^/inventory/(stock|movements)$"),
    re.compile(r"^/inventory/deposits(?:/[0-9a-fA-F-]{36}/status)?$"),
    re.compile(r"^/inventory/products/(unmapped|bulk)$"),
    # Official wilayas and communes (order editing drop-downs).
    re.compile(r"^/geo/wilayas$"),
)

# Settings shared by TEST and LIVE. The API accepts writes to them only from a
# LIVE key, so the dashboard (an authenticated merchant session) writes them with
# its LIVE credential whatever environment toggle is active.
_SHARED_CONFIG_PATHS = frozenset({"/risk-profile", "/shipping/settings", "/confirmation-settings"})


def _credential_environment(path: str, method: str, requested: str) -> str:
    if path.startswith("/billing/") or path == "/usage":
        return "live"  # plans, credits and the order quota are account-wide; the API refuses TEST keys
    shared = path in _SHARED_CONFIG_PATHS or path == "/phone-lists" or path.startswith("/phone-lists/")
    if method.upper() not in {"GET", "HEAD", "OPTIONS"} and shared:
        return "live"
    return requested


def _allowed(path: str) -> bool:
    return any(pattern.fullmatch(path) for pattern in _ALLOWED)


_ACTOR_NAME_MAX = 120


def _actor_headers(user, membership) -> dict[str, str]:
    """D18: who is acting, for the API's confirmation workspace. Trusted by the API
    only together with the internal key, which the browser never sees."""
    actor_id = "owner" if membership is None or membership.role == permissions.OWNER else str(membership.id)
    name = " ".join(part for part in (getattr(user, "first_name", ""), getattr(user, "last_name", "")) if part)
    if not name.strip():
        name = (getattr(user, "email", "") or "").split("@", 1)[0]
    # No control characters (CR/LF would split headers); collapse whitespace.
    name = "".join(ch for ch in name if unicodedata.category(ch)[0] != "C")
    name = " ".join(name.split())[:_ACTOR_NAME_MAX]
    headers = {
        "X-Ordium-Actor-Id": actor_id,
        "X-ORDIUM-Internal-Key": settings.ordium_internal_shared_secret,
    }
    if name:
        # Header values are latin-1; Arabic names travel UTF-8 percent-encoded.
        headers["X-Ordium-Actor-Name-Encoded"] = quote(name, safe="")
        if name.isascii() and name.isprintable():
            headers["X-Ordium-Actor-Name"] = name
    return headers

@router.api_route("/{path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"], include_in_schema=False)
async def proxy_dashboard(path: str, request: Request, response: Response, session_data=Depends(get_current_session), db: Session = Depends(get_db)):
    session, _user, _membership = session_data
    path = "/" + path.lstrip("/")
    if not _allowed(path):
        raise HTTPException(status_code=404, detail="Dashboard endpoint not found")
    # Dashboard keys carry full merchant access: the member's permissions are the gate.
    permitted, needed = permissions.allows(_membership, path, request.method)
    if not permitted:
        raise HTTPException(status_code=403, detail=f"permission_denied:{needed}")

    environment = request.headers.get("X-Ordium-Environment", "live").strip().lower()
    if environment not in {"test", "live"}:
        raise HTTPException(status_code=400, detail="Invalid dashboard environment")
    credential_env = _credential_environment(path, request.method, environment)
    raw_key = _decrypt_dashboard_key(session.ordium_live_api_key_encrypted if credential_env == "live" else session.ordium_api_key_encrypted)
    if not raw_key:
        raise HTTPException(status_code=401, detail="Dashboard credential is unavailable")

    query = request.url.query
    store_header = request.headers.get("X-Ordium-Store-ID")
    if store_header and "store_id=" not in query and (
        path.startswith("/notifications/")
        or path.startswith("/orders/")
        or path.startswith("/api-keys/")
        or path.startswith("/webhooks/")
        or path.startswith("/shipping/")
        or path.startswith("/inventory/")
        or path.startswith("/confirmation/")
    ):
        from urllib.parse import parse_qsl, urlencode
        params = parse_qsl(query, keep_blank_values=True)
        params.append(("store_id", store_header))
        query = urlencode(params)
    url = f"{settings.ordium_api_url.rstrip('/')}/api/v1{path}" + (f"?{query}" if query else "")
    body = await request.body()
    headers = {
        "Authorization": f"Bearer {raw_key}",
        "Content-Type": request.headers.get("content-type", "application/json"),
        "X-Ordium-Client-Version": request.headers.get("X-Ordium-Client-Version", "1.5.2-web"),
    }
    for name in ("Idempotency-Key", "X-Device-Fingerprint", "X-Simulation-IP", "X-Request-ID", "X-Ordium-Store-ID", "X-Ordium-Workspace"):
        value = request.headers.get(name)
        if value:
            headers[name] = value
    # Only whitelisted browser headers are copied above, so any X-Ordium-Actor-* or
    # internal key the browser sent is dropped; the identity comes from the session.
    headers.update(_actor_headers(_user, _membership))

    try:
        async with httpx.AsyncClient(timeout=15.0, follow_redirects=False) as client:
            upstream = await client.request(request.method, url, headers=headers, content=body)
    except httpx.RequestError as exc:
        raise HTTPException(status_code=502, detail="ORDIUM API is temporarily unavailable") from exc

    for name in ("X-Request-ID", "X-RateLimit-Limit", "X-RateLimit-Remaining", "X-RateLimit-Reset", "Retry-After", "X-Merchant-RateLimit-Limit", "X-Merchant-RateLimit-Remaining", "X-Ordium-Export-Truncated", "X-Ordium-Export-Rows"):
        if name in upstream.headers:
            response.headers[name] = upstream.headers[name]
    media_type = upstream.headers.get("content-type", "application/json")
    response.status_code = upstream.status_code
    return Response(content=upstream.content, status_code=upstream.status_code, media_type=media_type, headers={k:v for k,v in response.headers.items()})
