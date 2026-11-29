"""Report submission endpoint (SAFE-3, SAFE-1, FR-CALL-8)."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends

from api.core.errors import ErrorResponse
from api.v1.schemas.safety.reports import ReportCreateRequest, ReportCreateResponse
from api.v1.services.auth.dependencies import get_current_user_id
from api.v1.services.safety.reports import create_report

reports = APIRouter(tags=["Safety"])


@reports.post(
    "/reports",
    status_code=201,
    response_model=ReportCreateResponse,
    responses={
        404: {"model": ErrorResponse, "description": "not_found"},
        422: {"model": ErrorResponse, "description": "validation_failed"},
    },
)
async def submit_report(
    body: ReportCreateRequest,
    reporter_id: Annotated[UUID, Depends(get_current_user_id)],
) -> ReportCreateResponse:
    return await create_report(reporter_id, body)
