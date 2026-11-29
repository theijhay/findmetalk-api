"""Cloud feed and realtime subscription schemas (FR-CLOUD-3 to FR-CLOUD-7)."""

from uuid import UUID

from pydantic import BaseModel, Field

from api.v1.schemas.profiles.profile import IntentValue, PresenceStatusSummary


class CloudEntry(BaseModel):
    user_id: UUID
    display_name: str
    avatar_id: str
    languages: list[str]
    interests: list[str]
    intent: IntentValue | None = None
    country: str | None = None
    status: PresenceStatusSummary | None = None


class CloudFeedResponse(BaseModel):
    items: list[CloudEntry]
    next_cursor: str | None = None
    open_count: int


class CloudFilters(BaseModel):
    language: str | None = None
    country: str | None = None
    interests: list[str] = Field(default_factory=list)
    intent: IntentValue | None = None


class CloudSubscribeData(BaseModel):
    filters: CloudFilters = Field(default_factory=CloudFilters)


class CloudUnsubscribeData(BaseModel):
    pass


class CloudEntryEventData(BaseModel):
    entry: CloudEntry


class CloudEntryRemovedData(BaseModel):
    user_id: UUID


class CloudCountEventData(BaseModel):
    open_count: int
