"""Catalogue of the delivery companies that run on Ecotrack and that ORDIUM works with.

Every Ecotrack company exposes the same API; only the address differs. To add a company
ORDIUM has an agreement with, add one line below and deploy:

- ``code``: permanent identifier stored with merchant accounts and shipments (lowercase
  letters, digits and underscores). Never rename or reuse a code once merchants linked it.
- ``name``: the name merchants see in the dashboard.
- ``base_url``: the address merchants log in to at that company, e.g.
  ``https://my-courier.ecotrack.dz`` (no ``/api/v1`` suffix).
- ``enabled`` (optional, default true): false hides the company from new links and stops
  dispatch through it, without touching existing accounts.
- ``listed`` (optional, default true): false keeps the company working for accounts already
  linked (and for links made through the API by its code) but hides it from the merchant's
  list. Used for Ordium's own demo account, which must never receive real merchants' parcels.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import urlparse

ECOTRACK_COMPANIES: list[dict] = [
    {"code": "nitro_express", "name": "Nitro Express", "base_url": "https://nitroexpress.ecotrack.dz"},
    {"code": "ecotrack_demo", "name": "Ecotrack (تجريبي)", "base_url": "https://mono2.ecotrack.dz", "listed": False},
]

_CODE = re.compile(r"[a-z][a-z0-9_]{1,39}")
_HOST = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,}")
RESERVED_CODES = frozenset({"sandbox", "ecotrack"})


@dataclass(frozen=True)
class EcotrackCompany:
    code: str
    name: str
    base_url: str
    enabled: bool = True
    listed: bool = True


def normalize_base_url(value: str) -> str:
    """'my-courier.ecotrack.dz/api/v1/' -> 'https://my-courier.ecotrack.dz'."""
    text = (value or "").strip()
    if "://" not in text:
        text = "https://" + text
    parsed = urlparse(text)
    host = (parsed.hostname or "").lower().rstrip(".")
    if parsed.scheme != "https" or parsed.username or parsed.password or parsed.port not in (None, 443):
        raise ValueError(f"Ecotrack address must be https:// without a port or login: {value!r}")
    if not _HOST.fullmatch(host):
        raise ValueError(f"Ecotrack address is not a valid domain name: {value!r}")
    return f"https://{host}"


def load_companies(entries: list[dict]) -> dict[str, EcotrackCompany]:
    """Validates the catalogue; a bad entry fails loudly instead of half-working in production."""
    companies: dict[str, EcotrackCompany] = {}
    for entry in entries:
        code = str(entry.get("code", ""))
        name = str(entry.get("name", "")).strip()
        if not _CODE.fullmatch(code) or code in RESERVED_CODES:
            raise ValueError(f"Invalid Ecotrack company code: {code!r}")
        if code in companies:
            raise ValueError(f"Duplicate Ecotrack company code: {code!r}")
        if not name:
            raise ValueError(f"Ecotrack company {code!r} has no name")
        companies[code] = EcotrackCompany(
            code=code, name=name, base_url=normalize_base_url(str(entry.get("base_url", ""))),
            enabled=bool(entry.get("enabled", True)),
            listed=bool(entry.get("listed", True)),
        )
    return companies


COMPANIES: dict[str, EcotrackCompany] = load_companies(ECOTRACK_COMPANIES)
