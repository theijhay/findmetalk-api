"""Circle request, response and WebSocket event schemas (FR-GRP-1, FR-GRP-4, Spec 7.8)."""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel

from api.core.media import MediaToken

CircleType = Literal["open", "private"]
CircleState = Literal["forming", "active", "locked", "ended"]
CircleMemberRole = Literal["host", "member"]


class CircleMemberResponse(BaseModel):
    user_id: UUID
    display_name: str
    avatar_id: str
    role: CircleMemberRole
    joined_at: datetime
    muted: bool


class CircleResponse(BaseModel):
    id: UUID
    type: CircleType
    title: str | None
    language: str
    state: CircleState
    host_id: UUID
    max_size: int
    members: list[CircleMemberResponse]
    recorded: bool
    created_at: datetime


class CircleCreateRequest(BaseModel):
    type: CircleType
    title: str | None = None
    language: str


class CircleJoinResponse(BaseModel):
    circle: CircleResponse
    media: MediaToken


class CircleMemberJoinedEventData(BaseModel):
    circle_id: UUID
    member: CircleMemberResponse


class CircleMemberLeftEventData(BaseModel):
    circle_id: UUID
    user_id: UUID


class CircleHostChangedEventData(BaseModel):
    circle_id: UUID
    host_id: UUID


class CircleEndedEventData(BaseModel):
    circle_id: UUID
