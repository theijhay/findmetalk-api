"""Auth, session and consent endpoints (FR-AUTH-1, FR-AUTH-2, FR-AUTH-3, FR-AUTH-4)."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, Response

from api.core.client_ip import get_client_ip
from api.core.errors import ErrorResponse
from api.utils.settings import settings
from api.v1.models.auth.auth import User
from api.v1.schemas.auth.auth import (
    CodeRequest,
    CodeResponse,
    ConsentRequest,
    ConsentRequirements,
    InviteCreated,
    InviteListResponse,
    RefreshRequest,
    SignupModeResponse,
    TokenPair,
    UserMe,
    VerifyRequest,
    VerifyResponse,
)
from api.v1.services.auth.consent import accept_consent, current_consent_requirements
from api.v1.services.auth.dependencies import bearer_identity, get_current_user, get_signed_in_user
from api.v1.services.auth.email import EmailSender, get_email_sender
from api.v1.services.auth.invites import create_invite, delete_invite, list_invites
from api.v1.services.auth.otp import request_code, verify_code
from api.v1.services.auth.sessions import revoke_sessions, rotate_refresh_token, user_me
from api.v1.services.profiles.profile import has_profile

auth = APIRouter(prefix="/auth", tags=["Auth"])
account = APIRouter(tags=["Auth"])


@auth.get("/signup-mode", response_model=SignupModeResponse)
async def read_signup_mode() -> SignupModeResponse:
    return SignupModeResponse(signup_mode=settings.SIGNUP_MODE)


@auth.post(
    "/code",
    status_code=202,
    response_model=CodeResponse,
    responses={429: {"model": ErrorResponse, "description": "too_many_requests"}},
)
async def send_code(
    body: CodeRequest, request: Request, sender: Annotated[EmailSender, Depends(get_email_sender)]
) -> CodeResponse:
    return await request_code(body.email, get_client_ip(request), sender)


@auth.post(
    "/verify",
    response_model=VerifyResponse,
    responses={
        400: {"model": ErrorResponse, "description": "auth.code_invalid"},
        403: {"model": ErrorResponse, "description": "auth.invite_required"},
        429: {"model": ErrorResponse, "description": "too_many_requests"},
    },
)
async def check_code(body: VerifyRequest, request: Request) -> VerifyResponse:
    return await verify_code(body.email, body.code, get_client_ip(request), invite_code=body.invite_code)


@auth.post(
    "/refresh",
    response_model=TokenPair,
    responses={401: {"model": ErrorResponse, "description": "auth.session_expired"}},
)
async def refresh_session(body: RefreshRequest) -> TokenPair:
    return await rotate_refresh_token(body.refresh_token)


@auth.post("/logout", status_code=204, response_model=None)
async def logout(
    user: Annotated[User, Depends(get_signed_in_user)],
    identity: Annotated[tuple[UUID, UUID], Depends(bearer_identity)],
) -> Response:
    await revoke_sessions(user.id, session_id=identity[1])
    return Response(status_code=204)


@auth.post("/logout-all", status_code=204, response_model=None)
async def logout_all(user: Annotated[User, Depends(get_current_user)]) -> Response:
    await revoke_sessions(user.id)
    return Response(status_code=204)


@account.get("/consent/requirements", response_model=ConsentRequirements)
async def read_consent_requirements() -> ConsentRequirements:
    return await current_consent_requirements()


@account.get("/me", response_model=UserMe)
async def read_me(user: Annotated[User, Depends(get_signed_in_user)]) -> UserMe:
    return user_me(user, await current_consent_requirements(), has_profile=await has_profile(user.id))


@account.post(
    "/me/consent",
    response_model=UserMe,
    responses={409: {"model": ErrorResponse, "description": "consent.version_outdated"}},
)
async def submit_consent(body: ConsentRequest, user: Annotated[User, Depends(get_current_user)]) -> UserMe:
    return await accept_consent(user.id, body)


@account.post("/invites", status_code=201, response_model=InviteCreated)
async def issue_invite(user: Annotated[User, Depends(get_current_user)]) -> InviteCreated:
    return await create_invite(user.id)


@account.get("/invites", response_model=InviteListResponse)
async def read_invites(
    user: Annotated[User, Depends(get_current_user)],
    cursor: str | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> InviteListResponse:
    return await list_invites(user.id, cursor=cursor, limit=limit)


@account.delete(
    "/invites/{invite_id}",
    status_code=204,
    response_model=None,
    responses={404: {"model": ErrorResponse, "description": "not_found"}},
)
async def remove_invite(invite_id: UUID, user: Annotated[User, Depends(get_current_user)]) -> Response:
    await delete_invite(user.id, invite_id)
    return Response(status_code=204)
