"""Privacy settings schemas (spec 8.7)."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, StrictBool

IntentVisibility = Literal["everyone", "nobody"]
PhotoVisibility = Literal["card", "hidden"]


class PrivacySettings(BaseModel):
    show_country: bool = False
    intent_visibility: IntentVisibility = "everyone"
    photo_visibility: PhotoVisibility = "card"
    hide_recents: bool = False


class PrivacySettingsPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    show_country: StrictBool | None = None
    intent_visibility: IntentVisibility | None = None
    photo_visibility: PhotoVisibility | None = None
    hide_recents: StrictBool | None = None
