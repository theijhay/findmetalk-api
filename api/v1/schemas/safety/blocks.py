"""Request and response schemas for permanent blocks (SAFE-2)."""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel

BlockSource = Literal["manual", "report", "call", "circle"]


class BlockCreateRequest(BaseModel):
    user_id: UUID
    call_id: UUID | None = None
    circle_id: UUID | None = None


class BlockCreateResponse(BaseModel):
    user_id: UUID
    created_at: datetime


class BlockListItem(BaseModel):
    user_id: UUID
    display_name: str
    avatar_id: str
    created_at: datetime


class BlockListResponse(BaseModel):
    items: list[BlockListItem]
    next_cursor: str | None = None
