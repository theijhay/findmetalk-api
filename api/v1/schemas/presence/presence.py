"""Presence state, status and WebSocket event schemas (FR-CLOUD-1, FR-CLOUD-2, FR-AUTH-5)."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, StrictBool, StrictStr

from api.v1.schemas.profiles.profile import PresenceStatusSummary, StatusPreset

PresenceStateValue = Literal["closed", "open", "in_call", "in_circle"]

STATUS_PRESET_SET: frozenset[str] = frozenset(
    {
        "just_chat",
        "rough_day",
        "happy_to_listen",
        "cant_sleep",
        "practicing_language",
        "bored_say_hi",
        "study_break",
    }
)


class PresenceStatusInput(BaseModel):
    preset: StatusPreset | None = None
    custom: StrictStr | None = None


class PresenceOpenRequest(BaseModel):
    status: PresenceStatusInput | None = None
    take_over: StrictBool = False


class PresenceState(BaseModel):
    state: PresenceStateValue
    status: PresenceStatusSummary | None = None
    opened_at: datetime | None = None
    heartbeat_interval_seconds: int
    ttl_seconds: int


class PresenceHeartbeatData(BaseModel):
    pass


class PresenceTakenOverData(BaseModel):
    pass
