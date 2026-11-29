"""Durable call request model (FR-CALL-1 to FR-CALL-4, TR-2)."""

from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Text, func
from sqlalchemy.orm import Mapped, mapped_column

from api.db.database import Base


class CallRequest(Base):
    __tablename__ = "call_requests"
    __table_args__ = (
        CheckConstraint(
            "state IN ('ringing', 'accepted', 'skipped', 'expired', 'cancelled', 'failed')",
            name="ck_call_requests_state",
        ),
        CheckConstraint(
            "source IN ('browse', 'quick_match', 'recents')",
            name="ck_call_requests_source",
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    caller_id: Mapped[UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    callee_id: Mapped[UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    state: Mapped[str] = mapped_column(Text, nullable=False)
    source: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
