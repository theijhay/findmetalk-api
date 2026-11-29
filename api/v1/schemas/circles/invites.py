"""Schemas for private circle invite links and previews (FR-GRP-2)."""

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, Field

from api.v1.schemas.circles.circles import CircleType


class CircleInviteCreateRequest(BaseModel):
    expires_in_hours: int | None = Field(default=None, ge=1, le=720)
    max_uses: int | None = Field(default=None, ge=1, le=1000)


class CircleInviteCreateResponse(BaseModel):
    id: UUID
    code: str
    link: str
    expires_at: datetime | None
    max_uses: int | None
    uses: int
    revoked_at: datetime | None


class CircleInviteItem(BaseModel):
    id: UUID
    expires_at: datetime | None
    max_uses: int | None
    uses: int
    revoked_at: datetime | None


class CircleInviteListResponse(BaseModel):
    items: list[CircleInviteItem]
    next_cursor: str | None = None


class CircleMemberPreview(BaseModel):
    display_name: str
    avatar_id: str


class CircleInvitePreviewResponse(BaseModel):
    circle_id: UUID
    title: str | None
    type: CircleType
    language: str
    member_count: int
    members: list[CircleMemberPreview]
    recorded: bool
