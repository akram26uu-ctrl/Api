"""Who is acting on a request (D18).

The control plane adds ``X-Ordium-Actor-Id`` / ``X-Ordium-Actor-Name`` for the
signed-in team member, together with ``X-ORDIUM-Internal-Key``. The identity is
trusted only when that key matches the internal shared secret; otherwise the
actor is the API key itself (``api_key:<id>``), so a merchant's own API client
can never pose as a team member.
"""
from __future__ import annotations

import re
import secrets
import unicodedata
from urllib.parse import unquote

from fastapi import Request

from app.core.config import settings
from app.models.api_key import ApiKey
from app.services.confirmation_service import Actor

INTERNAL_KEY_HEADER = "X-ORDIUM-Internal-Key"
ACTOR_ID_HEADER = "X-Ordium-Actor-Id"
ACTOR_NAME_HEADER = "X-Ordium-Actor-Name"
# UTF-8 percent-encoded name: HTTP header values are latin-1, Arabic names are not.
ACTOR_NAME_ENCODED_HEADER = "X-Ordium-Actor-Name-Encoded"

API_KEY_ACTOR_PREFIX = "api_key:"
# Member UUIDs and ``owner``; no ``:`` so a header can never look like an API-key actor.
_ACTOR_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")
_NAME_MAX = 120


def _internal_key_valid(request: Request) -> bool:
    configured = settings.ordium_internal_shared_secret
    supplied = request.headers.get(INTERNAL_KEY_HEADER)
    if not configured or not supplied:
        return False
    # Starlette decodes header values as latin-1, so this encode cannot fail.
    return secrets.compare_digest(supplied.encode("latin-1"), configured.encode("utf-8"))


def _clean_name(value: str | None) -> str | None:
    if not value:
        return None
    # Drop control characters (CR/LF and friends) and collapse whitespace.
    cleaned = "".join(ch for ch in value if unicodedata.category(ch)[0] != "C")
    cleaned = " ".join(cleaned.split())[:_NAME_MAX]
    return cleaned or None


def get_actor(request: Request, api_key: ApiKey) -> Actor:
    fallback = Actor(id=f"{API_KEY_ACTOR_PREFIX}{api_key.id}", name=None)
    if not _internal_key_valid(request):
        return fallback
    actor_id = (request.headers.get(ACTOR_ID_HEADER) or "").strip()
    if not _ACTOR_ID.fullmatch(actor_id):
        return fallback
    encoded = request.headers.get(ACTOR_NAME_ENCODED_HEADER)
    if encoded:
        name = unquote(encoded, encoding="utf-8", errors="replace")
    else:
        name = request.headers.get(ACTOR_NAME_HEADER)
    return Actor(id=actor_id, name=_clean_name(name))


def is_member_actor(actor: Actor) -> bool:
    """A team member signed in through the dashboard (not a bare API key)."""
    return not actor.id.startswith(API_KEY_ACTOR_PREFIX)
