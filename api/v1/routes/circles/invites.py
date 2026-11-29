"""Private circle invite routes (FR-GRP-2)."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response

from api.core.errors import ErrorResponse
from api.v1.schemas.circles.circles import CircleJoinResponse
from api.v1.schemas.circles.invites import (
    CircleInviteCreateRequest,
    CircleInviteCreateResponse,
    CircleInviteListResponse,
    CircleInvitePreviewResponse,
)
from api.v1.services.auth.dependencies import get_consented_user_id, get_current_user_id
from api.v1.services.circles.invites import (
    create_circle_invite,
    join_circle_by_invite,
    list_circle_invites,
    preview_circle_invite,
    revoke_circle_invite,
)

circle_invites = APIRouter(tags=["Circles"])


@circle_invites.post(
    "/circles/{circle_id}/invites",
    status_code=201,
    response_model=CircleInviteCreateResponse,
    responses={
        403: {"model": ErrorResponse, "description": "forbidden"},
        404: {"model": ErrorResponse, "description": "not_found"},
    },
)
async def issue_circle_invite(
    circle_id: UUID,
    host_id: Annotated[UUID, Depends(get_current_user_id)],
    body: CircleInviteCreateRequest | None = None,
) -> CircleInviteCreateResponse:
    return await create_circle_invite(circle_id, host_id, body or CircleInviteCreateRequest())


@circle_invites.get(
    "/circles/{circle_id}/invites",
    response_model=CircleInviteListResponse,
    responses={
        403: {"model": ErrorResponse, "description": "forbidden"},
        404: {"model": ErrorResponse, "description": "not_found"},
    },
)
async def read_circle_invites(
    circle_id: UUID,
    host_id: Annotated[UUID, Depends(get_current_user_id)],
    cursor: str | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> CircleInviteListResponse:
    return await list_circle_invites(circle_id, host_id, cursor=cursor, limit=limit)


@circle_invites.delete(
    "/circles/{circle_id}/invites/{invite_id}",
    status_code=204,
    response_model=None,
    responses={
        403: {"model": ErrorResponse, "description": "forbidden"},
        404: {"model": ErrorResponse, "description": "not_found"},
    },
)
async def delete_circle_invite(
    circle_id: UUID,
    invite_id: UUID,
    host_id: Annotated[UUID, Depends(get_current_user_id)],
) -> Response:
    await revoke_circle_invite(circle_id, invite_id, host_id)
    return Response(status_code=204)


@circle_invites.get(
    "/circle-invites/{code}",
    response_model=CircleInvitePreviewResponse,
    responses={404: {"model": ErrorResponse, "description": "circle.invite_invalid"}},
)
async def read_circle_invite_preview(
    code: str,
    _viewer_id: Annotated[UUID, Depends(get_current_user_id)],
) -> CircleInvitePreviewResponse:
    return await preview_circle_invite(code)


@circle_invites.post(
    "/circle-invites/{code}/join",
    response_model=CircleJoinResponse,
    responses={
        403: {"model": ErrorResponse, "description": "consent.required"},
        404: {"model": ErrorResponse, "description": "circle.invite_invalid"},
        409: {"model": ErrorResponse, "description": "circle.unavailable or call.already_active"},
    },
)
async def accept_circle_invite(
    code: str,
    user_id: Annotated[UUID, Depends(get_consented_user_id)],
) -> CircleJoinResponse:
    return await join_circle_by_invite(code, user_id=user_id)
