"""Circle core endpoints: create, get, media-token and leave (FR-GRP-1, FR-GRP-4, Spec 7.8)."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Response

from api.core.errors import ErrorResponse
from api.core.media import MediaToken
from api.v1.schemas.circles.circles import CircleCreateRequest, CircleJoinResponse, CircleResponse
from api.v1.services.auth.dependencies import get_consented_user_id, get_current_user_id
from api.v1.services.circles.circles import (
    create_circle,
    get_circle,
    issue_circle_media_token,
    leave_circle,
)

circles = APIRouter(tags=["Circles"])


@circles.post(
    "/circles",
    status_code=201,
    response_model=CircleJoinResponse,
    responses={
        403: {"model": ErrorResponse, "description": "consent.required"},
        409: {"model": ErrorResponse, "description": "call.already_active"},
        422: {"model": ErrorResponse, "description": "validation_failed"},
    },
)
async def create_new_circle(
    body: CircleCreateRequest,
    host_id: Annotated[UUID, Depends(get_consented_user_id)],
) -> CircleJoinResponse:
    return await create_circle(host_id, body)


@circles.get(
    "/circles/{circle_id}",
    response_model=CircleResponse,
    responses={404: {"model": ErrorResponse, "description": "not_found"}},
)
async def read_circle(
    circle_id: UUID,
    viewer_id: Annotated[UUID, Depends(get_current_user_id)],
) -> CircleResponse:
    return await get_circle(circle_id, viewer_id=viewer_id)


@circles.post(
    "/circles/{circle_id}/media-token",
    response_model=MediaToken,
    responses={404: {"model": ErrorResponse, "description": "not_found"}},
)
async def refresh_circle_media_token(
    circle_id: UUID,
    user_id: Annotated[UUID, Depends(get_current_user_id)],
) -> MediaToken:
    return await issue_circle_media_token(circle_id, user_id=user_id)


@circles.post("/circles/{circle_id}/leave", status_code=204, response_model=None)
async def leave_active_circle(
    circle_id: UUID,
    user_id: Annotated[UUID, Depends(get_current_user_id)],
) -> Response:
    await leave_circle(circle_id, user_id=user_id)
    return Response(status_code=204)
