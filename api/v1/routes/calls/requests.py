"""Call request endpoints (FR-CALL-1 to FR-CALL-4, TR-2, TR-3)."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Response

from api.core.errors import ErrorResponse
from api.v1.schemas.calls.calls import CallAcceptResponse, CallResponse
from api.v1.schemas.calls.feedback import CallFeedbackRequest
from api.v1.schemas.calls.requests import (
    CallRequestCreate,
    CallRequestResponse,
    QuickMatchRequest,
)
from api.v1.services.auth.dependencies import get_consented_user_id, get_current_user_id
from api.v1.services.calls.calls import accept_and_start_call, end_call_by_participant, get_call
from api.v1.services.calls.feedback import submit_call_feedback
from api.v1.services.calls.quick_match import quick_match_call_request
from api.v1.services.calls.requests import (
    cancel_call_request,
    create_call_request,
    get_call_request,
    skip_call_request,
)

calls = APIRouter(tags=["Calls"])


@calls.post(
    "/call-requests",
    status_code=201,
    response_model=CallRequestResponse,
    responses={
        403: {"model": ErrorResponse, "description": "consent.required or call.caller_not_open"},
        409: {"model": ErrorResponse, "description": "call.unavailable or call.already_active"},
    },
)
async def send_call_request(
    body: CallRequestCreate, caller_id: Annotated[UUID, Depends(get_consented_user_id)]
) -> CallRequestResponse:
    return await create_call_request(caller_id, body.callee_id, source=body.source)


@calls.post(
    "/call-requests/quick-match",
    status_code=201,
    response_model=CallRequestResponse,
    responses={
        403: {"model": ErrorResponse, "description": "consent.required or call.caller_not_open"},
        409: {"model": ErrorResponse, "description": "call.no_one_available or call.already_active"},
    },
)
async def quick_match_request(
    caller_id: Annotated[UUID, Depends(get_consented_user_id)],
    body: QuickMatchRequest | None = None,
) -> CallRequestResponse:
    req = body or QuickMatchRequest()
    return await quick_match_call_request(caller_id, req.filters)


@calls.get(
    "/call-requests/{request_id}",
    response_model=CallRequestResponse,
    responses={404: {"model": ErrorResponse, "description": "not_found"}},
)
async def read_call_request(
    request_id: UUID, viewer_id: Annotated[UUID, Depends(get_current_user_id)]
) -> CallRequestResponse:
    return await get_call_request(request_id, viewer_id=viewer_id)


@calls.post(
    "/call-requests/{request_id}/accept",
    response_model=CallAcceptResponse,
    responses={
        404: {"model": ErrorResponse, "description": "not_found"},
        409: {"model": ErrorResponse, "description": "call.request_closed"},
    },
)
async def accept_request(
    request_id: UUID, callee_id: Annotated[UUID, Depends(get_current_user_id)]
) -> CallAcceptResponse:
    return await accept_and_start_call(request_id, callee_id=callee_id)


@calls.post(
    "/call-requests/{request_id}/skip",
    status_code=204,
    response_model=None,
    responses={
        404: {"model": ErrorResponse, "description": "not_found"},
        409: {"model": ErrorResponse, "description": "call.request_closed"},
    },
)
async def skip_request(
    request_id: UUID, callee_id: Annotated[UUID, Depends(get_current_user_id)]
) -> Response:
    await skip_call_request(request_id, callee_id=callee_id)
    return Response(status_code=204)


@calls.post(
    "/call-requests/{request_id}/cancel",
    status_code=204,
    response_model=None,
    responses={
        404: {"model": ErrorResponse, "description": "not_found"},
        409: {"model": ErrorResponse, "description": "call.request_closed"},
    },
)
async def cancel_request(
    request_id: UUID, caller_id: Annotated[UUID, Depends(get_current_user_id)]
) -> Response:
    await cancel_call_request(request_id, caller_id=caller_id)
    return Response(status_code=204)


@calls.get(
    "/calls/{call_id}",
    response_model=CallResponse,
    responses={404: {"model": ErrorResponse, "description": "not_found"}},
)
async def read_call(call_id: UUID, viewer_id: Annotated[UUID, Depends(get_current_user_id)]) -> CallResponse:
    return await get_call(call_id, viewer_id=viewer_id)


@calls.post(
    "/calls/{call_id}/end",
    response_model=CallResponse,
    responses={404: {"model": ErrorResponse, "description": "not_found"}},
)
async def finish_call(
    call_id: UUID, participant_id: Annotated[UUID, Depends(get_current_user_id)]
) -> CallResponse:
    return await end_call_by_participant(call_id, participant_id=participant_id)


@calls.put(
    "/calls/{call_id}/feedback",
    status_code=204,
    response_model=None,
    responses={
        404: {"model": ErrorResponse, "description": "not_found"},
        422: {"model": ErrorResponse, "description": "validation_failed"},
    },
)
async def rate_call(
    call_id: UUID,
    body: CallFeedbackRequest,
    participant_id: Annotated[UUID, Depends(get_current_user_id)],
) -> Response:
    await submit_call_feedback(call_id, from_user_id=participant_id, rating=body.rating)
    return Response(status_code=204)
