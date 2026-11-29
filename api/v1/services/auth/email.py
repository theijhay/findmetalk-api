"""Email delivery boundary; the console provider keeps addresses and codes out of logs."""

from typing import Protocol
from uuid import UUID

from api.utils.logger import logger


class EmailSender(Protocol):
    async def send_code(self, *, email: str, code: str) -> None: ...


class AlertEmailSender(Protocol):
    async def send_priority_report_alert(
        self,
        *,
        to_email: str,
        report_id: UUID,
        reason: str,
        priority: str,
    ) -> None: ...


class ConsoleEmailSender:
    async def send_code(self, *, email: str, code: str) -> None:
        logger.info("development email delivery", extra={"outcome": "accepted"})

    async def send_priority_report_alert(
        self,
        *,
        to_email: str,
        report_id: UUID,
        reason: str,
        priority: str,
    ) -> None:
        _ = to_email
        logger.info(
            "priority report alert delivery",
            extra={
                "outcome": "accepted",
                "report_id": str(report_id),
                "reason": reason,
                "priority": priority,
            },
        )


def get_email_sender() -> EmailSender:
    return ConsoleEmailSender()


def get_alert_email_sender() -> AlertEmailSender:
    return ConsoleEmailSender()
