"""Validate live sessions, suspended account allowlist and current consent (FR-AUTH-2, FR-AUTH-3)."""

from typing import Annotated
from uuid import UUID

from fastapi import Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from api.v1.models.auth.auth import User
from api.v1.services.auth.consent import current_consent_requirements
from api.v1.services.auth.sessions import access_identity, active_user

_bearer = HTTPBearer(auto_error=False)


def bearer_identity(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> tuple[UUID, UUID]:
    if credentials is None:
        raise HTTPException(401, detail="unauthorized", headers={"WWW-Authenticate": "Bearer"})
    return access_identity(credentials.credentials)


async def get_signed_in_user(identity: Annotated[tuple[UUID, UUID], Depends(bearer_identity)]) -> User:
    """Allow suspended users only on routes explicitly permitted by the appeals contract."""
    return await active_user(*identity)


async def get_current_user(user: Annotated[User, Depends(get_signed_in_user)]) -> User:
    if user.status == "suspended":
        raise HTTPException(403, detail="account.suspended")
    return user


async def get_consented_user(user: Annotated[User, Depends(get_current_user)]) -> User:
    """Refuse open-to-talk, calling and circle actions until current consent is accepted."""
    requirements = await current_consent_requirements()
    if not requirements.is_satisfied_by(
        age_confirmed_at=user.age_confirmed_at,
        rules_version_accepted=user.rules_version_accepted,
        recording_notice_version_accepted=user.recording_notice_version_accepted,
    ):
        raise HTTPException(403, detail="consent.required")
    return user


async def get_current_user_id(user: Annotated[User, Depends(get_current_user)]) -> UUID:
    return user.id


async def get_consented_user_id(user: Annotated[User, Depends(get_consented_user)]) -> UUID:
    return user.id


async def get_current_session_identity(
    user: Annotated[User, Depends(get_current_user)],
    identity: Annotated[tuple[UUID, UUID], Depends(bearer_identity)],
) -> tuple[UUID, UUID]:
    return user.id, identity[1]


async def get_consented_session_identity(
    user: Annotated[User, Depends(get_consented_user)],
    identity: Annotated[tuple[UUID, UUID], Depends(bearer_identity)],
) -> tuple[UUID, UUID]:
    return user.id, identity[1]
