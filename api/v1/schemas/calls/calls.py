"""Voice call lifecycle schemas and WebSocket events (FR-CALL-6 to FR-CALL-9, Spec 7.5)."""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel

from api.core.media import MediaToken
from api.v1.schemas.calls.requests import CallRequestResponse

CallEndReason = Literal[
    "hangup_caller",
    "hangup_callee",
    "blocked",
    "reported",
    "network",
    "timeout",
    "admin",
]


class CallParticipant(BaseModel):
    user_id: UUID
    display_name: str
    avatar_id: str


class CallResponse(BaseModel):
    id: UUID
    request_id: UUID
    participants: list[CallParticipant]
    started_at: datetime
    ended_at: datetime | None = None
    recorded: bool


class CallAcceptResponse(BaseModel):
    request: CallRequestResponse
    call: CallResponse
    media: MediaToken


class CallStartedEventData(BaseModel):
    call: CallResponse
    media: MediaToken


class CallParticipantEventData(BaseModel):
    call_id: UUID
    user_id: UUID


class CallEndedEventData(BaseModel):
    call_id: UUID
