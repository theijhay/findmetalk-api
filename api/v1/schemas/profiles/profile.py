"""Profile setup, editing and public profile card schemas (FR-PROF-1 to FR-PROF-5)."""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, StrictStr

IntentValue = Literal["want_to_talk", "happy_to_listen"]
UiLanguage = Literal["en", "pcm", "yo", "ha", "ig", "fr"]
StatusPreset = Literal[
    "just_chat",
    "rough_day",
    "happy_to_listen",
    "cant_sleep",
    "practicing_language",
    "bored_say_hi",
    "study_break",
]


class AvatarOption(BaseModel):
    id: str
    url: str


class InterestOption(BaseModel):
    id: str


class LanguageOption(BaseModel):
    code: str


class ProfileOptions(BaseModel):
    avatars: list[AvatarOption]
    interests: list[InterestOption]
    languages: list[LanguageOption]
    intents: list[IntentValue]
    ui_languages: list[UiLanguage]


class ProfilePhotoSummary(BaseModel):
    id: UUID
    url: str
    moderation_state: Literal["pending", "approved", "rejected"]


class PresenceStatusSummary(BaseModel):
    preset: StatusPreset | None = None
    custom: str | None = None


class ProfileUpsertRequest(BaseModel):
    display_name: StrictStr
    avatar_id: StrictStr
    languages: list[StrictStr]
    interests: list[StrictStr] = []
    intent: StrictStr | None = None
    country: StrictStr | None = None
    ui_language: StrictStr = "en"


class ProfileMe(BaseModel):
    user_id: UUID
    display_name: str
    avatar_id: str
    photo: ProfilePhotoSummary | None = None
    languages: list[str]
    interests: list[str]
    intent: IntentValue | None = None
    country: str | None = None
    ui_language: UiLanguage
    updated_at: datetime


class ProfileCard(BaseModel):
    user_id: UUID
    display_name: str
    avatar_id: str
    photo_url: str | None = None
    languages: list[str]
    interests: list[str]
    intent: IntentValue | None = None
    country: str | None = None
    status: PresenceStatusSummary | None = None
