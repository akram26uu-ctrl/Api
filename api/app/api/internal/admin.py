"""Audit sink for the ordi admin CLI running in the Control Plane container.

Control Plane admin actions (user disable, logout, ...) are recorded here so every
operator action lives in one audit_logs table. Internal-only: nginx returns 404 for
/internal/ and the shared secret is required.
"""

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.api.dependencies import get_database
from app.api.internal.dependencies import require_internal_service
from app.services.audit_service import AuditService

router = APIRouter(prefix="/admin", tags=["Internal"], include_in_schema=False)


class AdminAuditRequest(BaseModel):
    action: str = Field(min_length=1, max_length=60, pattern=r"^[a-z_]+$")
    resource_type: str = Field(default="user", max_length=40, pattern=r"^[a-z_]+$")
    resource_id: str = Field(max_length=255)
    by: str = Field(max_length=64)
    reason: str = Field(min_length=1, max_length=500)
    ip: str | None = Field(default=None, max_length=45)
    details: dict[str, str | int | None] = Field(default_factory=dict)


@router.post("/audit")
def record_admin_action(data: AdminAuditRequest, db: Session = Depends(get_database),
                        _=Depends(require_internal_service)):
    entry = AuditService(db).record(
        action=f"admin.{data.action}", resource_type=data.resource_type, resource_id=data.resource_id,
        environment="live", ip_address=data.ip or None,
        metadata={"by": data.by, "reason": data.reason, **data.details},
    )
    db.commit()
    return {"id": str(entry.id)}
