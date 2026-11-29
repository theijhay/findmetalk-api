"""Recents endpoints (FR-RECENT-1..FR-RECENT-3)."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response

from api.core.errors import ErrorResponse
from api.v1.schemas.calls.recents import RecentAddRequest, RecentItem, RecentListResponse
from api.v1.services.auth.dependencies import get_current_user_id
from api.v1.services.calls.recents import add_recent, list_recents, remove_recent

recents = APIRouter(tags=["Recents"])


@recents.get("/recents", response_model=RecentListResponse)
async def read_recents(
    user_id: Annotated[UUID, Depends(get_current_user_id)],
    cursor: str | None = None,
    limit: Annotated[int, Query(ge=1, le=50)] = 50,
) -> RecentListResponse:
    return await list_recents(user_id, cursor=cursor, limit=limit)


@recents.post(
    "/recents",
    status_code=201,
    response_model=RecentItem,
    responses={
        404: {"model": ErrorResponse, "description": "not_found"},
        422: {"model": ErrorResponse, "description": "validation_failed"},
    },
)
async def create_recent(
    body: RecentAddRequest,
    user_id: Annotated[UUID, Depends(get_current_user_id)],
) -> RecentItem:
    return await add_recent(user_id, body)


@recents.delete("/recents/{user_id}", status_code=204, response_model=None)
async def delete_recent(
    user_id: UUID,
    current_user_id: Annotated[UUID, Depends(get_current_user_id)],
) -> Response:
    await remove_recent(current_user_id, user_id)
    return Response(status_code=204)
