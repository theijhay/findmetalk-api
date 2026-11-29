"""Automatic suspension on distinct-reporter threshold and priority moderator alerts (SAFE-4, Spec 11.3)."""

from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy import func, select

from api.core.actor import SYSTEM
from api.db.database import AsyncSessionLocal
from api.utils.settings import settings
from api.v1.models.safety.moderation_action import ModerationAction
from api.v1.models.safety.report import Report
from api.v1.schemas.admin.audit import AuditAction
from api.v1.schemas.admin.config import ConfigKey
from api.v1.services.admin import audit
from api.v1.services.admin.config import get_config
from api.v1.services.auth.email import get_alert_email_sender
from api.v1.services.auth.sessions import set_user_status
from api.v1.services.safety.suspension import notify_user_suspended


async def _autoflag_threshold() -> int:
    value = await get_config(ConfigKey.AUTOFLAG_REPORTER_THRESHOLD)
    return int(value) if isinstance(value, int) else 3


async def _autoflag_window_hours() -> int:
    value = await get_config(ConfigKey.AUTOFLAG_WINDOW_HOURS)
    return int(value) if isinstance(value, int) else 24


async def evaluate_autoflag_and_alerts(report: Report, *, already_suspended: bool = False) -> UUID | None:
    """Send moderator alert for high-priority reports and auto-suspend at distinct-reporter threshold."""
    if report.priority == "high" and settings.MODERATION_ALERT_EMAIL:
        sender = get_alert_email_sender()
        await sender.send_priority_report_alert(
            to_email=settings.MODERATION_ALERT_EMAIL,
            report_id=report.id,
            reason=report.reason,
            priority=report.priority,
        )

    if already_suspended:
        return None

    threshold = await _autoflag_threshold()
    window_hours = await _autoflag_window_hours()
    cutoff = datetime.now(UTC) - timedelta(hours=window_hours)

    action_id: UUID | None = None
    async with AsyncSessionLocal.begin() as db:
        distinct_reporters = int(
            await db.scalar(
                select(func.count(func.distinct(Report.reporter_id))).where(
                    Report.reported_user_id == report.reported_user_id,
                    Report.created_at >= cutoff,
                )
            )
            or 0
        )
        if distinct_reporters >= threshold:
            previous = await set_user_status(db, report.reported_user_id, status="suspended")
            if previous == "active":
                action = ModerationAction(
                    id=uuid4(),
                    action="suspend",
                    user_id=report.reported_user_id,
                    report_id=report.id,
                    moderator_id=None,
                    reason="Automatic temporary suspension pending review",
                    ends_at=None,
                )
                db.add(action)
                await db.flush()
                action_id = action.id
                await audit.record(
                    db,
                    actor=SYSTEM,
                    action=AuditAction.USER_SUSPENDED,
                    target_type="user",
                    target_id=report.reported_user_id,
                    metadata={
                        "reason": "autoflag_threshold",
                        "moderation_action_id": str(action.id),
                        "distinct_reporters": distinct_reporters,
                        "window_hours": window_hours,
                    },
                )

    if action_id is not None:
        await notify_user_suspended(
            report.reported_user_id,
            moderation_action_id=action_id,
            final_event=("account.suspended", {"moderation_action_id": str(action_id)}),
        )
    return action_id
