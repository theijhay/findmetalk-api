"""Small group voice circles and membership records (FR-GRP-1, FR-GRP-4, Spec 7.8)."""

from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from api.db.database import Base


class Circle(Base):
    __tablename__ = "circles"
    __table_args__ = (
        CheckConstraint("type IN ('open', 'private')", name="ck_circles_type"),
        CheckConstraint("state IN ('forming', 'active', 'locked', 'ended')", name="ck_circles_state"),
        CheckConstraint("max_size >= 3 AND max_size <= 50", name="ck_circles_max_size"),
        Index("ix_circles_type_state_lang", "type", "state", "language"),
    )

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    type: Mapped[str] = mapped_column(String(16), nullable=False)
    title: Mapped[str | None] = mapped_column(String(40), nullable=True)
    language: Mapped[str] = mapped_column(String(16), nullable=False)
    state: Mapped[str] = mapped_column(
        String(16), nullable=False, server_default=text("'active'"), default="active"
    )
    host_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    max_size: Mapped[int] = mapped_column(Integer, nullable=False)
    room_name: Mapped[str] = mapped_column(Text, unique=True, nullable=False)
    recorded: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false"), default=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class CircleMember(Base):
    __tablename__ = "circle_members"
    __table_args__ = (
        CheckConstraint("role IN ('host', 'member')", name="ck_circle_members_role"),
        Index("ix_circle_members_circle_active", "circle_id", "left_at"),
        Index("ix_circle_members_user_active", "user_id", "left_at"),
    )

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    circle_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("circles.id", ondelete="CASCADE"), nullable=False
    )
    user_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    role: Mapped[str] = mapped_column(String(16), nullable=False)
    muted: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"), default=False)
    joined_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    left_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    removed_by_host: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false"), default=False
    )
