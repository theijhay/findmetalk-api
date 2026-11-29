"""Report submission, immediate reporter block, underage suspension and hooks (SAFE-3, SAFE-1, TR-7)."""

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from uuid import UUID, uuid4

from fastapi import HTTPException

from api.core.actor import SYSTEM, Actor
from api.core.errors import raise_validation_error
from api.db.database import AsyncSessionLocal
from api.v1.models.safety.report import Report
from api.v1.schemas.admin.audit import AuditAction
from api.v1.schemas.safety.reports import (
    HIGH_PRIORITY_REASONS,
    ReportCreateRequest,
    ReportCreateResponse,
    ReportPriority,
)
from api.v1.services.admin import audit
from api.v1.services.auth.sessions import set_user_status, user_exists
from api.v1.services.safety.block_actions import ensure_block_in_tx
from api.v1.services.safety.blocks import notify_block_created
from api.v1.services.safety.suspension import notify_user_suspended

ReportCreatedListener = Callable[[Report], Awaitable[None]]
_report_created_listeners: list[ReportCreatedListener] = []


def register_report_created_listener(listener: ReportCreatedListener) -> None:
    if listener not in _report_created_listeners:
        _report_created_listeners.append(listener)


async def create_report(reporter_id: UUID, body: ReportCreateRequest) -> ReportCreateResponse:
    if reporter_id == body.reported_user_id:
        raise_validation_error([("reported_user_id", "safety.cannot_report_self")])
    if not await user_exists(body.reported_user_id):
        raise HTTPException(404, detail="not_found")

    cleaned_note = body.note.strip() if body.note is not None else None
    if cleaned_note == "":
        cleaned_note = None
    priority: ReportPriority = "high" if body.reason in HIGH_PRIORITY_REASONS else "normal"
    now = datetime.now(UTC)
    suspended_now = False

    async with AsyncSessionLocal.begin() as db:
        report = Report(
            id=uuid4(),
            reporter_id=reporter_id,
            reported_user_id=body.reported_user_id,
            reason=body.reason,
            priority=priority,
            status="open",
            note=cleaned_note,
            call_id=body.call_id,
            circle_id=body.circle_id,
            photo_id=body.photo_id,
            created_at=now,
        )
        db.add(report)
        await db.flush()

        await audit.record(
            db,
            actor=Actor(type="user", id=reporter_id),
            action=AuditAction.REPORT_CREATED,
            target_type="report",
            target_id=report.id,
            metadata={
                "reported_user_id": str(body.reported_user_id),
                "reason": body.reason,
                "priority": priority,
                "call_id": str(body.call_id) if body.call_id is not None else None,
                "circle_id": str(body.circle_id) if body.circle_id is not None else None,
                "photo_id": str(body.photo_id) if body.photo_id is not None else None,
            },
        )

        await ensure_block_in_tx(
            db,
            blocker_id=reporter_id,
            blocked_id=body.reported_user_id,
            source="report",
            call_id=body.call_id,
            circle_id=body.circle_id,
        )

        if body.reason == "underage":
            previous = await set_user_status(db, body.reported_user_id, status="suspended")
            if previous == "active":
                suspended_now = True
                await audit.record(
                    db,
                    actor=SYSTEM,
                    action=AuditAction.USER_SUSPENDED,
                    target_type="user",
                    target_id=body.reported_user_id,
                    metadata={"reason": "underage_report", "report_id": str(report.id)},
                )

        db.expunge(report)

    # Ends any active 1:1 call between reporter and reported user with reason="reported"
    # and removes both from each other's cloud.
    await notify_block_created(reporter_id, body.reported_user_id, "report")

    if suspended_now:
        await notify_user_suspended(body.reported_user_id)

    for listener in list(_report_created_listeners):
        await listener(report)

    return ReportCreateResponse(id=report.id, created_at=report.created_at)
