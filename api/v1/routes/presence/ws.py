"""WebSocket ticket issuance and realtime gateway routes (Spec 10.1, TR-4)."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, WebSocket

from api.core.errors import ErrorResponse
from api.v1.schemas.presence.ws import WsTicketResponse
from api.v1.services.auth.dependencies import get_current_session_identity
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
