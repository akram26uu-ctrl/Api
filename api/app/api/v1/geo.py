"""Reference data: the official wilayas and communes, so a store can offer
drop-downs instead of free text and check a location before sending an order."""
from fastapi import APIRouter, Depends, HTTPException, Query

from app.api.dependencies import get_current_api_key
from app.core.algeria_geo import all_communes, verify_location
from app.models.api_key import ApiKey

router = APIRouter(prefix="/geo", tags=["Geo"])


@router.get("/wilayas")
def list_wilayas(include_communes: bool = Query(default=False), _: ApiKey = Depends(get_current_api_key)):
    data = all_communes()
    return {
        "data": [
            {"code": code, "name": entry["name"], "name_ar": entry["name_ar"],
             **({"communes": entry["communes"]} if include_communes else {"commune_count": len(entry["communes"])})}
            for code, entry in data.items()
        ]
    }


@router.get("/wilayas/{code}/communes")
def list_communes(code: str, _: ApiKey = Depends(get_current_api_key)):
    entry = all_communes().get(code.zfill(2))
    if entry is None:
        raise HTTPException(status_code=404, detail="Wilaya not found")
    return {"code": code.zfill(2), "name": entry["name"], "name_ar": entry["name_ar"], "data": entry["communes"]}


@router.get("/verify")
def verify(
    wilaya: str = Query(min_length=1, max_length=100),
    commune: str | None = Query(default=None, max_length=100),
    _: ApiKey = Depends(get_current_api_key),
):
    """Same check the risk engine applies to an order's wilaya and commune."""
    return verify_location(wilaya, commune)
