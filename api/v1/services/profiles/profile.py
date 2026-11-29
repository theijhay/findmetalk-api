"""Profile setup, validation and privacy-filtered card lookup (FR-PROF-1 to FR-PROF-5)."""

from datetime import UTC, datetime
from typing import cast
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from api.core.errors import raise_validation_error
from api.db.database import AsyncSessionLocal
from api.v1.models.profiles.profile import Profile
from api.v1.models.profiles.settings import UserPrivacySettings
from api.v1.schemas.profiles.profile import (
    IntentValue,
    PresenceStatusSummary,
    ProfileCard,
    ProfileMe,
    ProfileUpsertRequest,
    UiLanguage,
)
from api.v1.schemas.safety.text import TextKind
from api.v1.services.auth.sessions import is_user_visible
from api.v1.services.presence.store import get_live_status
from api.v1.services.profiles.options import (
    AVATAR_ID_SET,
    INTENT_SET,
    INTEREST_ID_SET,
    ISO_COUNTRY_CODES,
    LANGUAGE_CODE_SET,
    UI_LANGUAGE_SET,
)
from api.v1.services.safety.blocks import is_blocked_either_way
from api.v1.services.safety.text_moderation import check_text


def _dedupe(items: list[str]) -> list[str]:
    return list(dict.fromkeys(items))


def _to_profile_me(row: Profile) -> ProfileMe:
    return ProfileMe(
        user_id=row.user_id,
        display_name=row.display_name,
        avatar_id=row.avatar_id,
        photo=None,
        languages=list(row.languages),
        interests=list(row.interests),
        intent=cast(IntentValue | None, row.intent),
        country=row.country,
        ui_language=cast(UiLanguage, row.ui_language),
        updated_at=row.updated_at,
    )


def profile_to_card(row: Profile, *, status: PresenceStatusSummary | None = None) -> ProfileCard:
    return ProfileCard(
        user_id=row.user_id,
        display_name=row.display_name,
        avatar_id=row.avatar_id,
        photo_url=None,
        languages=list(row.languages),
        interests=list(row.interests),
        intent=cast(IntentValue | None, row.intent) if row.intent_visibility == "everyone" else None,
        country=row.country if row.show_country else None,
        status=status,
    )


async def has_profile(user_id: UUID, *, session: AsyncSession | None = None) -> bool:
    if session is not None:
        return (await session.scalar(select(Profile.user_id).where(Profile.user_id == user_id))) is not None
    async with AsyncSessionLocal() as db:
        return (await db.scalar(select(Profile.user_id).where(Profile.user_id == user_id))) is not None


async def get_profile_me(user_id: UUID) -> ProfileMe:
    async with AsyncSessionLocal() as db:
        row = await db.get(Profile, user_id)
    if row is None:
        raise HTTPException(404, detail="profile.not_created")
    return _to_profile_me(row)


async def upsert_profile_me(user_id: UUID, body: ProfileUpsertRequest) -> ProfileMe:
    errors: list[tuple[str, str]] = []

    display_name = body.display_name.strip()
    if not (2 <= len(display_name) <= 24):
        errors.append(("display_name", "profile.display_name_length"))
    else:
        verdict = await check_text(display_name, TextKind.DISPLAY_NAME)
        if not verdict.ok and verdict.code is not None:
            errors.append(("display_name", verdict.code))

    if body.avatar_id not in AVATAR_ID_SET:
        errors.append(("avatar_id", "profile.unknown_avatar"))

    languages = _dedupe(body.languages)
    if not (1 <= len(languages) <= 3):
        errors.append(("languages", "profile.languages_count"))
    elif any(lang not in LANGUAGE_CODE_SET for lang in languages):
        errors.append(("languages", "profile.unknown_language"))

    interests = _dedupe(body.interests)
    if len(interests) > 5:
        errors.append(("interests", "profile.interests_count"))
    elif any(interest not in INTEREST_ID_SET for interest in interests):
        errors.append(("interests", "profile.unknown_interest"))

    if body.intent is not None and body.intent not in INTENT_SET:
        errors.append(("intent", "profile.unknown_intent"))

    country: str | None = None
    if body.country is not None:
        normalized_country = body.country.strip().upper()
        if normalized_country not in ISO_COUNTRY_CODES:
            errors.append(("country", "profile.unknown_country"))
        else:
            country = normalized_country

    if body.ui_language not in UI_LANGUAGE_SET:
        errors.append(("ui_language", "profile.unknown_ui_language"))

    if errors:
        raise_validation_error(errors)

    now = datetime.now(UTC)
    async with AsyncSessionLocal.begin() as db:
        row = await db.get(Profile, user_id, with_for_update=True)
        privacy = await db.get(UserPrivacySettings, user_id)
        if row is None:
            row = Profile(
                user_id=user_id,
                display_name=display_name,
                avatar_id=body.avatar_id,
                languages=languages,
                interests=interests,
                intent=body.intent,
                country=country,
                show_country=privacy.show_country if privacy is not None else False,
                intent_visibility=privacy.intent_visibility if privacy is not None else "everyone",
                photo_visibility=privacy.photo_visibility if privacy is not None else "card",
                hide_recents=privacy.hide_recents if privacy is not None else False,
                ui_language=body.ui_language,
                updated_at=now,
            )
            db.add(row)
            await db.flush()
        else:
            row.display_name = display_name
            row.avatar_id = body.avatar_id
            row.languages = languages
            row.interests = interests
            row.intent = body.intent
            row.country = country
            row.ui_language = body.ui_language
            row.updated_at = now

    return _to_profile_me(row)


async def get_profile_card(
    target_user_id: UUID,
    *,
    viewer_id: UUID,
    status: PresenceStatusSummary | None = None,
) -> ProfileCard:
    if target_user_id != viewer_id and await is_blocked_either_way(viewer_id, target_user_id):
        raise HTTPException(404, detail="not_found")
    if not await is_user_visible(target_user_id):
        raise HTTPException(404, detail="not_found")
    async with AsyncSessionLocal() as db:
        row = await db.get(Profile, target_user_id)
    if row is None:
        raise HTTPException(404, detail="not_found")
    live_status = status if status is not None else await get_live_status(target_user_id)
    return profile_to_card(row, status=live_status)


async def get_profile_cards_by_ids(
    user_ids: list[UUID],
    *,
    statuses: dict[UUID, PresenceStatusSummary] | None = None,
) -> dict[UUID, ProfileCard]:
    if not user_ids:
        return {}
    async with AsyncSessionLocal() as db:
        rows = list((await db.scalars(select(Profile).where(Profile.user_id.in_(user_ids)))).all())
    status_map = statuses or {}
    return {row.user_id: profile_to_card(row, status=status_map.get(row.user_id)) for row in rows}
