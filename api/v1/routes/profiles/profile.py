"""Profile options, self profile CRUD and public profile cards (FR-PROF-1 to FR-PROF-5)."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends

from api.core.errors import ErrorResponse
from api.v1.schemas.profiles.profile import ProfileCard, ProfileMe, ProfileOptions, ProfileUpsertRequest
from api.v1.schemas.profiles.settings import PrivacySettings, PrivacySettingsPatch
from api.v1.services.auth.dependencies import get_current_user_id
from api.v1.services.profiles.options import get_profile_options
from api.v1.services.profiles.profile import get_profile_card, get_profile_me, upsert_profile_me
from api.v1.services.profiles.settings import get_privacy_settings, patch_privacy_settings

profiles = APIRouter(tags=["Profiles"])


@profiles.get("/profile/options", response_model=ProfileOptions)
async def read_profile_options() -> ProfileOptions:
    return get_profile_options()


@profiles.get(
    "/profile/me",
    response_model=ProfileMe,
    responses={404: {"model": ErrorResponse, "description": "profile.not_created"}},
)
async def read_profile_me(user_id: Annotated[UUID, Depends(get_current_user_id)]) -> ProfileMe:
    return await get_profile_me(user_id)


@profiles.put("/profile/me", response_model=ProfileMe)
async def write_profile_me(
    body: ProfileUpsertRequest, user_id: Annotated[UUID, Depends(get_current_user_id)]
) -> ProfileMe:
    return await upsert_profile_me(user_id, body)


@profiles.get(
    "/profiles/{user_id}",
    response_model=ProfileCard,
    responses={404: {"model": ErrorResponse, "description": "not_found"}},
)
async def read_profile_card(
    user_id: UUID, viewer_id: Annotated[UUID, Depends(get_current_user_id)]
) -> ProfileCard:
    return await get_profile_card(user_id, viewer_id=viewer_id)


@profiles.get("/me/settings", response_model=PrivacySettings)
async def read_my_settings(user_id: Annotated[UUID, Depends(get_current_user_id)]) -> PrivacySettings:
    return await get_privacy_settings(user_id)


@profiles.patch("/me/settings", response_model=PrivacySettings)
async def update_my_settings(
    body: PrivacySettingsPatch, user_id: Annotated[UUID, Depends(get_current_user_id)]
) -> PrivacySettings:
    return await patch_privacy_settings(user_id, body)
