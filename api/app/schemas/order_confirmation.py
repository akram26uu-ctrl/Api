from datetime import datetime, timedelta, timezone
from typing import Literal
from pydantic import BaseModel, Field, model_validator


ConfirmationChannel = Literal["whatsapp", "manual_call"]
# D1 outcomes plus the two legacy values the current dashboard still sends:
# ``contact_started`` (no queue effect) and ``callback_requested`` (alias of callback).
ConfirmationOutcome = Literal[
    "contact_started", "confirmed", "cancelled", "no_answer", "callback", "callback_requested",
    "wrong_number", "duplicate", "postponed", "needs_review",
]
# D2: reasons a person may pick. ``unreachable`` is set automatically only (D9).
CancelReasonCode = Literal[
    "changed_mind", "price_too_high", "delivery_fee", "delivery_too_slow",
    "ordered_elsewhere", "never_ordered", "out_of_coverage", "other",
]

CALLBACK_MAX_DAYS = 14   # D4
POSTPONE_MAX_DAYS = 60   # D5


class ConfirmationAttemptCreate(BaseModel):
    channel: ConfirmationChannel
    outcome: ConfirmationOutcome
    notes: str | None = Field(default=None, max_length=1000)
    reason_code: str | None = Field(default=None, max_length=40)
    callback_at: datetime | None = None
    handle_seconds: int | None = Field(default=None, ge=0, le=86400)

    @model_validator(mode="after")
    def _check_outcome_fields(self) -> "ConfirmationAttemptCreate":
        if self.outcome == "cancelled":
            # Optional here so the deployed dashboard and existing API clients, which
            # cancel without a reason, keep working; the queue workspace requires it
            # (enforced in create_confirmation_attempt). ``unreachable`` stays automatic.
            if self.reason_code is not None and self.reason_code not in CancelReasonCode.__args__:
                raise ValueError("reason_code must be one of: "
                                 + ", ".join(CancelReasonCode.__args__))
        elif self.outcome in ("wrong_number", "duplicate"):
            self.reason_code = self.outcome
        else:
            self.reason_code = None

        if self.callback_at is not None and self.callback_at.tzinfo is None:
            # A browser datetime-local value has no offset; reading it as UTC would be
            # one hour off for Algiers, so the client must send an explicit offset.
            raise ValueError("callback_at must include a timezone offset")
        limits = {"callback": CALLBACK_MAX_DAYS, "callback_requested": CALLBACK_MAX_DAYS,
                  "postponed": POSTPONE_MAX_DAYS}
        if self.outcome in limits:
            if self.callback_at is None:
                if self.outcome != "callback_requested":
                    raise ValueError("callback_at is required for this outcome")
            else:
                now = datetime.now(timezone.utc)
                if self.callback_at <= now:
                    raise ValueError("callback_at must be in the future")
                if self.callback_at > now + timedelta(days=limits[self.outcome]):
                    raise ValueError(f"callback_at must be within {limits[self.outcome]} days")
        else:
            self.callback_at = None
        return self


class ConfirmationAttemptResponse(BaseModel):
    id: str
    order_id: str
    channel: str
    outcome: str
    notes: str | None
    created_at: datetime


class ConfirmationAttemptList(BaseModel):
    data: list[ConfirmationAttemptResponse]
    status: str
