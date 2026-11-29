"""Media reconnect token and LiveKit webhook routes (Spec 10.4, TR-5, FR-CALL-6)."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Request, Response

from api.core.errors import ErrorResponse
from api.core.media import MediaToken
from api.v1.services.auth.dependencies import get_current_user_id
from api.v1.services.media_tokens.livekit import (
    dispatch_livekit_webhook,
    issue_call_media_token,
    verify_livekit_webhook,
)

media = APIRouter(tags=["Media"])


@media.post(
    "/calls/{call_id}/media-token",
    response_model=MediaToken,
    responses={
        404: {"model": ErrorResponse, "description": "not_found"},
        409: {"model": ErrorResponse, "description": "call.ended"},
    },
)
async def refresh_call_media_token(
    call_id: UUID, user_id: Annotated[UUID, Depends(get_current_user_id)]
) -> MediaToken:
    return await issue_call_media_token(call_id, user_id)


@media.post(
    "/webhooks/livekit",
    status_code=204,
    response_model=None,
    responses={401: {"model": ErrorResponse, "description": "unauthorized"}},
)
async def receive_livekit_webhook(request: Request) -> Response:
    raw_body = await request.body()
    payload = verify_livekit_webhook(raw_body, request.headers.get("authorization"))
    await dispatch_livekit_webhook(payload)
    return Response(status_code=204)
