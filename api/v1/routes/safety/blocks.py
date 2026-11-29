"""Block endpoints (SAFE-2, FR-CALL-8, FR-CLOUD-5, FR-RECENT-3, TR-7)."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response

from api.core.errors import ErrorResponse
from api.v1.schemas.safety.blocks import (
    BlockCreateRequest,
    BlockCreateResponse,
    BlockListResponse,
)
from api.v1.services.auth.dependencies import get_current_user_id
from api.v1.services.safety.block_actions import create_block, list_blocks

safety = APIRouter(tags=["Safety"])


@safety.post(
    "/blocks",
    status_code=201,
    response_model=BlockCreateResponse,
    responses={
        200: {"model": BlockCreateResponse, "description": "Existing block (idempotent)"},
        404: {"model": ErrorResponse, "description": "not_found"},
        422: {"model": ErrorResponse, "description": "validation_failed"},
    },
)
async def add_block(
    body: BlockCreateRequest,
    response: Response,
    blocker_id: Annotated[UUID, Depends(get_current_user_id)],
) -> BlockCreateResponse:
    result, created = await create_block(
        blocker_id=blocker_id,
        blocked_id=body.user_id,
        call_id=body.call_id,
        circle_id=body.circle_id,
    )
    response.status_code = 201 if created else 200
    return result


@safety.get("/blocks", response_model=BlockListResponse)
async def read_blocks(
    blocker_id: Annotated[UUID, Depends(get_current_user_id)],
    cursor: str | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> BlockListResponse:
    return await list_blocks(blocker_id, cursor=cursor, limit=limit)
