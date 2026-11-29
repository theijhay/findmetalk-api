"""Per-user privacy settings model (spec 8.7)."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import Boolean, CheckConstraint, DateTime, ForeignKey, Text, func, text
from sqlalchemy.orm import Mapped, mapped_column

from api.db.database import Base


class UserPrivacySettings(Base):
    __tablename__ = "user_privacy_settings"
    __table_args__ = (
        CheckConstraint(
            "intent_visibility IN ('everyone', 'nobody')",
            name="ck_user_privacy_settings_intent_visibility",
        ),
        CheckConstraint(
            "photo_visibility IN ('card', 'hidden')",
            name="ck_user_privacy_settings_photo_visibility",
        ),
    )

    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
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
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )
