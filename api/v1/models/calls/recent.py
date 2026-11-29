"""Private per-user list of recent voice-call partners (FR-RECENT-1..FR-RECENT-3)."""

from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, UniqueConstraint
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from api.db.database import Base


class Recent(Base):
    __tablename__ = "recents"
    __table_args__ = (
        UniqueConstraint("user_id", "other_user_id", name="uq_recents_user_other"),
        CheckConstraint("user_id <> other_user_id", name="ck_recents_not_self"),
        Index("ix_recents_user_last_call", "user_id", "last_call_at"),
    )

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    other_user_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    call_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("calls.id", ondelete="SET NULL"), nullable=True
    )
    last_call_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
