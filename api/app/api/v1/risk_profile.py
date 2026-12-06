from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy.orm import Session

from app.api.dependencies import (
    get_database,
    require_api_scope,
    require_shared_config_write,
    SHARED_CONFIG_SCOPE_HEADER,
)
from app.models.merchant import Merchant
from app.repositories.risk_profile_repository import (
    RiskProfileRepository,
)
from app.schemas.risk_profile import RiskProfileResponse, RiskProfileUpdate
from app.services.audit_service import AuditService
from app.services.risk_service import RiskService


router = APIRouter(
    prefix="/risk-profile",
    tags=["Risk Profile"],
)


def profile_to_response(
    profile,
) -> RiskProfileResponse:
    return RiskProfileResponse(
        id=str(profile.id),
        merchant_id=str(profile.merchant_id),

        high_cancel_rate_threshold=(
            profile.high_cancel_rate_threshold
        ),
        high_cancel_rate_min_orders=(
            profile.high_cancel_rate_min_orders
        ),
        high_cancel_rate_score=(
            profile.high_cancel_rate_score
        ),

        phone_reuse_threshold=(
            profile.phone_reuse_threshold
        ),
        phone_reuse_score=(
            profile.phone_reuse_score
        ),

        device_reuse_threshold=(
            profile.device_reuse_threshold
        ),
        device_reuse_score=(
            profile.device_reuse_score
        ),

        address_reuse_threshold=(
            profile.address_reuse_threshold
        ),
        address_reuse_score=(
            profile.address_reuse_score
        ),

        multiple_customers_same_phone_threshold=(
            profile.multiple_customers_same_phone_threshold
        ),
        multiple_customers_same_phone_score=(
            profile.multiple_customers_same_phone_score
        ),

        multiple_phones_same_device_threshold=(
            profile.multiple_phones_same_device_threshold
        ),
        multiple_phones_same_device_score=(
            profile.multiple_phones_same_device_score
        ),

        high_order_frequency_count=(
            profile.high_order_frequency_count
        ),
        high_order_frequency_window_minutes=(
            profile.high_order_frequency_window_minutes
        ),
        high_order_frequency_score=(
            profile.high_order_frequency_score
        ),

        high_ip_frequency_count=(
            profile.high_ip_frequency_count
        ),
        high_ip_frequency_window_minutes=(
            profile.high_ip_frequency_window_minutes
        ),
        high_ip_frequency_score=(
            profile.high_ip_frequency_score
        ),

        multiple_customers_same_ip_threshold=(
            profile.multiple_customers_same_ip_threshold
        ),
        multiple_customers_same_ip_score=(
            profile.multiple_customers_same_ip_score
        ),

        new_device_customer_min_orders=(
            profile.new_device_customer_min_orders
        ),
        new_device_score=(
            profile.new_device_score
        ),

        vpn_score=profile.vpn_score,
        low_quality_identity_score=profile.low_quality_identity_score,
        suspicious_phone_score=profile.suspicious_phone_score,
        address_location_mismatch_score=profile.address_location_mismatch_score,
        proxy_score=profile.proxy_score,

        review_threshold=profile.review_threshold,
        reject_threshold=profile.reject_threshold,
        max_score=profile.max_score,

        is_active=profile.is_active,
        version=int(profile.version),
        **{field: getattr(profile, field) for field in EXPOSED_SIGNAL_WEIGHTS},
        ai_review_mode=profile.ai_review_mode,
    )


EXPOSED_SIGNAL_WEIGHTS = (
    "tor_score",
    "bot_activity_score",
    "high_ip_reputation_score",
    "duplicate_order_score",
    "burst_ip_score",
    "customer_velocity_score",
    "phone_velocity_score",
    "device_velocity_score",
    "multiple_customers_same_address_score",
    "multiple_customers_same_device_score",
    "unusual_quantity_score",
    "unusual_value_score",
    "identity_cluster_score",
    "strong_identity_combination_score",
    "remote_wilaya_score",
    "unanswered_confirmation_score",
    "unverified_address_score",
)


@router.get(
    "",
    response_model=RiskProfileResponse,
)
def get_risk_profile(
    response: Response,
    db: Session = Depends(get_database),
    api_key = Depends(require_api_scope("risk_profile:read")),
):
    merchant = api_key.merchant
    if merchant is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or inactive API key",
        )

    repository = RiskProfileRepository(db)

    profile = repository.get_by_merchant_id(
        merchant.id,
    )

    if profile is None:
        profile = RiskService(
            db,
        )._get_or_create_profile(
            merchant.id,
        )
        # _get_or_create_profile only flushes; commit so the created profile
        # survives this request (previously every GET 500'd on the detached
        # instance during response serialization).
        db.commit()

    response.headers[SHARED_CONFIG_SCOPE_HEADER] = "merchant"
    return profile_to_response(profile)

@router.patch("", response_model=RiskProfileResponse)
def update_risk_profile(
    data: RiskProfileUpdate,
    response: Response,
    db: Session = Depends(get_database),
    api_key = Depends(require_shared_config_write("risk_profile:write")),
):
    profile = RiskProfileRepository(db).get_by_merchant_id(api_key.merchant_id)
    if profile is None:
        profile = RiskService(db)._get_or_create_profile(api_key.merchant_id)
        db.commit()
    values = data.model_dump(exclude_none=True)
    # Risk profiles hold numeric weights/thresholds and flags only; no secrets.
    before = {field: _audit_value(getattr(profile, field)) for field in values}
    for field, value in values.items():
        setattr(profile, field, value)
    # Validate the final pair, not just the individual deltas, so a combined
    # review/reject update can never persist an inverted threshold pair.
    if profile.review_threshold >= profile.reject_threshold:
        db.rollback()
        raise HTTPException(422, "review_threshold must be lower than reject_threshold")
    changed = sorted(f for f in values if before[f] != _audit_value(getattr(profile, f)))
    previous_version = int(profile.version)
    profile.version = previous_version + 1
    AuditService(db).record(
        action="risk_profile.updated", resource_type="risk_profile", resource_id=profile.id,
        merchant_id=api_key.merchant_id, api_key_id=api_key.id, environment=api_key.environment,
        metadata={
            "fields": changed,
            "before": {f: before[f] for f in changed},
            "after": {f: _audit_value(getattr(profile, f)) for f in changed},
            "previous_version": previous_version,
            "version": profile.version,
            "scope": "merchant",
        },
    )
    db.commit(); db.refresh(profile)
    response.headers[SHARED_CONFIG_SCOPE_HEADER] = "merchant"
    return profile_to_response(profile)


def _audit_value(value):
    if isinstance(value, (bool, int, float, str)) or value is None:
        return value
    return str(value)
