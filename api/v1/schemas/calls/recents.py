"""Request and response schemas for Recents (FR-RECENT-1..FR-RECENT-3)."""

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel


class RecentAddRequest(BaseModel):
    user_id: UUID
    call_id: UUID


class RecentItem(BaseModel):
    user_id: UUID
    display_name: str
    avatar_id: str
    last_call_at: datetime
    is_open: bool


class RecentListResponse(BaseModel):
    items: list[RecentItem]
    next_cursor: str | None = None
