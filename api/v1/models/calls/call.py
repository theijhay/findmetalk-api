"""Durable 1:1 voice call model (FR-CALL-6 to FR-CALL-9, Spec 7.5)."""

from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import Boolean, CheckConstraint, DateTime, ForeignKey, Text, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from api.db.database import Base


class Call(Base):
    __tablename__ = "calls"
    __table_args__ = (
        CheckConstraint(
            "end_reason IS NULL OR end_reason IN "
            "('hangup_caller', 'hangup_callee', 'blocked', 'reported', 'network', 'timeout', 'admin')",
            name="ck_calls_end_reason",
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    request_id: Mapped[UUID] = mapped_column(
        ForeignKey("call_requests.id", ondelete="RESTRICT"), unique=True, nullable=False
    )
    caller_id: Mapped[UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    callee_id: Mapped[UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    room_name: Mapped[str] = mapped_column(Text, unique=True, nullable=False)
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    end_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    recorded: Mapped[bool] = mapped_column(
        Boolean, server_default=text("false"), default=False, nullable=False
    )
    quality_summary: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
