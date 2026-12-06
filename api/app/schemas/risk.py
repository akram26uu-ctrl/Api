from pydantic import BaseModel, ConfigDict, Field

from app.models.enums import RiskDecision, RiskEventType


class RiskEventResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    event_type: RiskEventType
    score_impact: int
    event_data: dict | None = None


class RiskExplanationResponse(BaseModel):
    risk_signal_count: int = 0
    identity_cluster_size: int = 0
    identity_confidence: int = 0
    identity_match_reasons: list[str] = Field(default_factory=list)
    business_context: dict = Field(default_factory=dict)
    # How much of the delivery location matches the official wilaya/commune
    # list: level "full" | "partial" | "none" (see algeria_geo.verify_location).
    address_verification: dict | None = None


class RiskAssessmentResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    assessment_id: str
    score: int = Field(ge=0, le=100)
    decision: RiskDecision
    model_version: str
    rules_version: str
    risk_profile_version: int
    execution_time_ms: float | None = None
    explanation: RiskExplanationResponse | None = None
    events: list[RiskEventResponse]
    # "pending" while a language-model review is queued for this order.
    ai_review: str | None = None
