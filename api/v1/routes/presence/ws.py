"""WebSocket ticket issuance, realtime gateway and Open-to-talk presence routes (FR-CLOUD-1, TR-4)."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response, WebSocket

from api.core.errors import ErrorResponse
from api.v1.schemas.presence.cloud import CloudFeedResponse
from api.v1.schemas.presence.presence import PresenceOpenRequest, PresenceState, PresenceStatusInput
from api.v1.schemas.presence.ws import WsTicketResponse
from api.v1.services.auth.dependencies import (
    get_consented_session_identity,
    get_current_session_identity,
    get_current_user_id,
)
from api.v1.services.presence.cloud import list_cloud_entries
from api.v1.services.presence.presence import (
    close_presence,
    get_presence,
    open_presence,
    update_presence_status,
)
from api.v1.services.presence.ws import handle_websocket, issue_ws_ticket

presence = APIRouter(tags=["Realtime"])


@presence.post(
    "/ws/tickets",
    status_code=201,
    response_model=WsTicketResponse,
    responses={401: {"model": ErrorResponse, "description": "unauthorized"}},
)
async def create_ws_ticket(
    identity: Annotated[tuple[UUID, UUID], Depends(get_current_session_identity)],
) -> WsTicketResponse:
    return await issue_ws_ticket(*identity)


@presence.websocket("/ws")
async def websocket_gateway(websocket: WebSocket) -> None:
    await handle_websocket(websocket)


@presence.get("/presence", response_model=PresenceState, tags=["Presence"])
async def read_presence(user_id: Annotated[UUID, Depends(get_current_user_id)]) -> PresenceState:
    return await get_presence(user_id)


@presence.put(
    "/presence",
    response_model=PresenceState,
    tags=["Presence"],
    responses={
        403: {"model": ErrorResponse, "description": "consent.required"},
        404: {"model": ErrorResponse, "description": "profile.not_created"},
        409: {"model": ErrorResponse, "description": "presence.open_elsewhere"},
    },
)
async def turn_on_presence(
    body: PresenceOpenRequest,
    identity: Annotated[tuple[UUID, UUID], Depends(get_consented_session_identity)],
) -> PresenceState:
    return await open_presence(identity[0], identity[1], body)


@presence.patch(
    "/presence/status",
    response_model=PresenceState,
    tags=["Presence"],
    responses={409: {"model": ErrorResponse, "description": "presence.not_open"}},
)
async def patch_presence_status(
    body: PresenceStatusInput,
    identity: Annotated[tuple[UUID, UUID], Depends(get_current_session_identity)],
) -> PresenceState:
    return await update_presence_status(identity[0], identity[1], body)


@presence.delete("/presence", status_code=204, response_model=None, tags=["Presence"])
async def turn_off_presence(user_id: Annotated[UUID, Depends(get_current_user_id)]) -> Response:
    await close_presence(user_id)
    return Response(status_code=204)


@presence.get("/cloud", response_model=CloudFeedResponse, tags=["Cloud"])
async def read_cloud_feed(
    viewer_id: Annotated[UUID, Depends(get_current_user_id)],
    language: str | None = None,
    country: str | None = None,
    interests: str | None = None,
    intent: str | None = None,
    cursor: str | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> CloudFeedResponse:
    return await list_cloud_entries(
        viewer_id,
        language=language,
        country=country,
        interests_csv=interests,
        intent=intent,
        cursor=cursor,
        limit=limit,
    )
