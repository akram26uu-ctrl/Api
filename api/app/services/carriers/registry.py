"""Maps carrier codes to adapters, gated by environment."""
from __future__ import annotations

from app.core.config import settings
from app.services.carriers import ecotrack_companies
from app.services.carriers.base import CarrierAdapter
from app.services.carriers.ecotrack import EcotrackCarrier
from app.services.carriers.sandbox import SandboxCarrier


class CarrierNotAvailable(Exception):
    def __init__(self, code: str, environment: str) -> None:
        super().__init__(f"carrier {code!r} is not available in {environment!r}")
        self.code = code
        self.environment = environment


# Real couriers run in live only, so test-environment orders never create real parcels.
ECOTRACK_ENVIRONMENT = "live"


def get_adapter(code: str, credentials: dict, environment: str) -> CarrierAdapter:
    if code == "sandbox" and environment == "test":
        return SandboxCarrier(credentials)
    company = ecotrack_companies.COMPANIES.get(code)
    if company is not None and company.enabled and environment == ECOTRACK_ENVIRONMENT:
        return EcotrackCarrier(credentials, base_url=company.base_url, code=company.code, name=company.name)
    raise CarrierNotAvailable(code, environment)


def available_carriers(environment: str) -> list[dict]:
    """Couriers a merchant can link. ``platform`` tells the dashboard which form to show:
    ``ecotrack`` couriers ask for the merchant's API token only."""
    if environment == "test":
        return [{"code": "sandbox", "display_name": "Sandbox", "capabilities": SandboxCarrier.capabilities,
                 "platform": None}]
    if environment != ECOTRACK_ENVIRONMENT:
        return []
    return [
        {"code": company.code, "display_name": company.name, "capabilities": EcotrackCarrier.capabilities,
         "platform": "ecotrack"}
        for company in ecotrack_companies.COMPANIES.values()
        if company.enabled and (company.listed or settings.show_unlisted_carriers)
    ]
