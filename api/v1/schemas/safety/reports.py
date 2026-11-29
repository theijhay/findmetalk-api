"""Request and response schemas for user reports (SAFE-3, SAFE-1)."""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field

ReportReason = Literal[
    "harassment",
    "sexual_content",
    "hate",
    "scam",
    "underage",
    "self_harm_concern",
    "other",
]
ReportPriority = Literal["normal", "high"]
ReportStatus = Literal["open", "reviewed", "dismissed", "actioned"]

HIGH_PRIORITY_REASONS: frozenset[str] = frozenset({"underage", "self_harm_concern"})


class ReportCreateRequest(BaseModel):
    reported_user_id: UUID
    reason: ReportReason
    note: str | None = Field(default=None, max_length=1000)
    call_id: UUID | None = None
    circle_id: UUID | None = None
    photo_id: UUID | None = None


class ReportCreateResponse(BaseModel):
    id: UUID
    created_at: datetime


class AccountSuspendedEventData(BaseModel):
    moderation_action_id: UUID
