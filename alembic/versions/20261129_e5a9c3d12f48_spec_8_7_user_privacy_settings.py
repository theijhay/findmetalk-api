"""Spec 8.7: create user_privacy_settings table

Revision ID: e5a9c3d12f48
Revises: d2f7b4c91e23
Create Date: 2026-11-29 16:41:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "e5a9c3d12f48"
down_revision: str | None = "d2f7b4c91e23"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "user_privacy_settings",
        sa.Column("user_id", sa.UUID(), sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("show_country", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("intent_visibility", sa.Text(), server_default=sa.text("'everyone'"), nullable=False),
        sa.Column("photo_visibility", sa.Text(), server_default=sa.text("'card'"), nullable=False),
        sa.Column("hide_recents", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint(
            "intent_visibility IN ('everyone', 'nobody')",
            name="ck_user_privacy_settings_intent_visibility",
        ),
        sa.CheckConstraint(
            "photo_visibility IN ('card', 'hidden')",
            name="ck_user_privacy_settings_photo_visibility",
        ),
    )


def downgrade() -> None:
    op.drop_table("user_privacy_settings")
