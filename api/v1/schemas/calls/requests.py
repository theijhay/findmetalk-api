"""Call request schemas and WebSocket event payloads (FR-CALL-1 to FR-CALL-4, TR-2)."""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field

from api.v1.schemas.profiles.profile import ProfileCard

CallRequestInternalState = Literal["ringing", "accepted", "skipped", "expired", "cancelled", "failed"]
CallRequestPublicState = Literal["ringing", "accepted", "skipped", "expired", "cancelled", "unavailable"]
CallRequestSource = Literal["browse", "quick_match", "recents"]
CallRequestCreateSource = Literal["browse", "recents"]


class CallRequestCreate(BaseModel):
    callee_id: UUID
    source: CallRequestCreateSource = "browse"


class QuickMatchFilters(BaseModel):
    language: str | None = None
    country: str | None = None


class QuickMatchRequest(BaseModel):
    filters: QuickMatchFilters = Field(default_factory=QuickMatchFilters)


class CallRequestResponse(BaseModel):
    id: UUID
    state: CallRequestPublicState
    source: CallRequestSource
    caller_id: UUID
    callee_id: UUID
    created_at: datetime
    expires_at: datetime


class CallIncomingEventData(BaseModel):
    request_id: UUID
    caller: ProfileCard
    expires_at: datetime


class CallRequestRefEventData(BaseModel):
    request_id: UUID
