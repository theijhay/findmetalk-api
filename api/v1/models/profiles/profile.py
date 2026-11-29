"""Durable user profiles and per-user privacy flags (FR-PROF-1 to FR-PROF-5, spec 8.7)."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import Boolean, CheckConstraint, DateTime, ForeignKey, Text, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from api.db.database import Base


class Profile(Base):
    __tablename__ = "profiles"
    __table_args__ = (
        CheckConstraint(
            "intent IS NULL OR intent IN ('want_to_talk', 'happy_to_listen')",
            name="ck_profiles_intent",
        ),
        CheckConstraint(
            "intent_visibility IN ('everyone', 'nobody')",
            name="ck_profiles_intent_visibility",
        ),
        CheckConstraint(
            "photo_visibility IN ('card', 'hidden')",
            name="ck_profiles_photo_visibility",
        ),
    )

    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    display_name: Mapped[str] = mapped_column(Text, nullable=False)
    avatar_id: Mapped[str] = mapped_column(Text, nullable=False)
    languages: Mapped[list[str]] = mapped_column(JSONB, nullable=False)
    interests: Mapped[list[str]] = mapped_column(
        JSONB, server_default=text("'[]'::jsonb"), default=list, nullable=False
    )
    intent: Mapped[str | None] = mapped_column(Text, nullable=True)
    country: Mapped[str | None] = mapped_column(Text, nullable=True)
    show_country: Mapped[bool] = mapped_column(
        Boolean, server_default=text("false"), default=False, nullable=False
    )
    intent_visibility: Mapped[str] = mapped_column(
        Text, server_default=text("'everyone'"), default="everyone", nullable=False
    )
    photo_visibility: Mapped[str] = mapped_column(
        Text, server_default=text("'card'"), default="card", nullable=False
    )
    hide_recents: Mapped[bool] = mapped_column(
        Boolean, server_default=text("false"), default=False, nullable=False
    )
    ui_language: Mapped[str] = mapped_column(Text, server_default=text("'en'"), default="en", nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )
