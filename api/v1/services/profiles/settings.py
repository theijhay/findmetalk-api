"""Per-user privacy settings read and partial update service (spec 8.7)."""

from datetime import UTC, datetime
from typing import cast
from uuid import UUID

from api.core.errors import raise_validation_error
from api.db.database import AsyncSessionLocal
from api.v1.models.profiles.profile import Profile
from api.v1.models.profiles.settings import UserPrivacySettings
from api.v1.schemas.profiles.settings import (
    IntentVisibility,
    PhotoVisibility,
    PrivacySettings,
    PrivacySettingsPatch,
)


def _to_schema(row: UserPrivacySettings | None) -> PrivacySettings:
    if row is None:
        return PrivacySettings()
    return PrivacySettings(
        show_country=row.show_country,
        intent_visibility=cast(IntentVisibility, row.intent_visibility),
        photo_visibility=cast(PhotoVisibility, row.photo_visibility),
        hide_recents=row.hide_recents,
    )


async def get_privacy_settings(user_id: UUID) -> PrivacySettings:
    async with AsyncSessionLocal() as db:
        row = await db.get(UserPrivacySettings, user_id)
    return _to_schema(row)


async def patch_privacy_settings(user_id: UUID, body: PrivacySettingsPatch) -> PrivacySettings:
    provided = body.model_fields_set
    null_errors = [
        (field, "settings.null_not_allowed") for field in sorted(provided) if getattr(body, field) is None
    ]
    if null_errors:
        raise_validation_error(null_errors)

    now = datetime.now(UTC)
    async with AsyncSessionLocal.begin() as db:
        row = await db.get(UserPrivacySettings, user_id, with_for_update=True)
        if row is None:
            row = UserPrivacySettings(user_id=user_id, updated_at=now)
            db.add(row)
        if "show_country" in provided and body.show_country is not None:
            row.show_country = body.show_country
        if "intent_visibility" in provided and body.intent_visibility is not None:
            row.intent_visibility = body.intent_visibility
        if "photo_visibility" in provided and body.photo_visibility is not None:
            row.photo_visibility = body.photo_visibility
        if "hide_recents" in provided and body.hide_recents is not None:
            row.hide_recents = body.hide_recents
        row.updated_at = now

        profile = await db.get(Profile, user_id, with_for_update=True)
        if profile is not None:
            profile.show_country = row.show_country
            profile.intent_visibility = row.intent_visibility
            profile.photo_visibility = row.photo_visibility
            profile.hide_recents = row.hide_recents

    return _to_schema(row)
