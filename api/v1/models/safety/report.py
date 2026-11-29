"""User, call, photo and circle reports (SAFE-3, SAFE-1, FR-CALL-8)."""

from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, String, func, text
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from api.db.database import Base


class Report(Base):
    __tablename__ = "reports"
    __table_args__ = (
        CheckConstraint("reporter_id <> reported_user_id", name="ck_reports_not_self"),
        CheckConstraint(
            "reason IN ('harassment', 'sexual_content', 'hate', 'scam', 'underage', "
            "'self_harm_concern', 'other')",
            name="ck_reports_reason",
        ),
        CheckConstraint("priority IN ('normal', 'high')", name="ck_reports_priority"),
        CheckConstraint("status IN ('open', 'reviewed', 'dismissed', 'actioned')", name="ck_reports_status"),
        Index("ix_reports_reported_created", "reported_user_id", "created_at"),
        Index("ix_reports_status_priority_created", "status", "priority", "created_at"),
    )

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    reporter_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    reported_user_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    reason: Mapped[str] = mapped_column(String(32), nullable=False)
    priority: Mapped[str] = mapped_column(String(16), nullable=False)
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, server_default=text("'open'"), default="open"
    )
    note: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    call_id: Mapped[UUID | None] = mapped_column(PG_UUID(as_uuid=True), nullable=True)
    circle_id: Mapped[UUID | None] = mapped_column(PG_UUID(as_uuid=True), nullable=True)
    photo_id: Mapped[UUID | None] = mapped_column(PG_UUID(as_uuid=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    resolved_by: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
