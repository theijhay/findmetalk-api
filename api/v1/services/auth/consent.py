"""Age confirmation and current rules/recording notice acceptance (FR-AUTH-2, SAFE-1, SAFE-8, REC-2)."""

from datetime import UTC, datetime
from uuid import UUID

from fastapi import HTTPException

from api.db.database import AsyncSessionLocal
from api.v1.models.auth.auth import User
from api.v1.schemas.admin.config import ConfigKey
from api.v1.schemas.auth.auth import MINIMUM_AGE, ConsentRequest, ConsentRequirements, UserMe
from api.v1.services.admin.config import get_config
from api.v1.services.auth.sessions import user_me
from api.v1.services.profiles.profile import has_profile


async def current_consent_requirements() -> ConsentRequirements:
    rules_version = await get_config(ConfigKey.RULES_VERSION)
    recording_notice_version = await get_config(ConfigKey.RECORDING_NOTICE_VERSION)
    if not isinstance(rules_version, str) or not isinstance(recording_notice_version, str):
        raise RuntimeError("config.value_invalid")
    return ConsentRequirements(
        minimum_age=MINIMUM_AGE,
        rules_version=rules_version,
        recording_notice_version=recording_notice_version,
    )


async def accept_consent(user_id: UUID, body: ConsentRequest) -> UserMe:
    requirements = await current_consent_requirements()
    if (
        body.rules_version != requirements.rules_version
        or body.recording_notice_version != requirements.recording_notice_version
    ):
        raise HTTPException(409, detail="consent.version_outdated")

    async with AsyncSessionLocal.begin() as db:
        user = await db.get(User, user_id, with_for_update=True)
        if user is None or user.status == "banned":
            raise HTTPException(401, detail="unauthorized", headers={"WWW-Authenticate": "Bearer"})
        if user.status == "suspended":
            raise HTTPException(403, detail="account.suspended")
        if user.age_confirmed_at is None:
            user.age_confirmed_at = datetime.now(UTC)
        user.rules_version_accepted = requirements.rules_version
        user.recording_notice_version_accepted = requirements.recording_notice_version

    return user_me(user, requirements, has_profile=await has_profile(user.id))
