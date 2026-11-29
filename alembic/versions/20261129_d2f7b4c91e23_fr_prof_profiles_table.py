"""FR-PROF-1 to FR-PROF-5: create profiles table

Revision ID: d2f7b4c91e23
Revises: c9e4a1b63f12
Create Date: 2026-11-29 16:34:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "d2f7b4c91e23"
down_revision: str | None = "c9e4a1b63f12"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "profiles",
        sa.Column("user_id", sa.UUID(), sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("display_name", sa.Text(), nullable=False),
        sa.Column("avatar_id", sa.Text(), nullable=False),
        sa.Column("languages", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column(
            "interests",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column("intent", sa.Text(), nullable=True),
        sa.Column("country", sa.Text(), nullable=True),
        sa.Column("show_country", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("intent_visibility", sa.Text(), server_default=sa.text("'everyone'"), nullable=False),
        sa.Column("photo_visibility", sa.Text(), server_default=sa.text("'card'"), nullable=False),
        sa.Column("hide_recents", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("ui_language", sa.Text(), server_default=sa.text("'en'"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint(
            "intent IS NULL OR intent IN ('want_to_talk', 'happy_to_listen')",
            name="ck_profiles_intent",
        ),
        sa.CheckConstraint(
            "intent_visibility IN ('everyone', 'nobody')",
            name="ck_profiles_intent_visibility",
        ),
        sa.CheckConstraint(
            "photo_visibility IN ('card', 'hidden')",
            name="ck_profiles_photo_visibility",
        ),
    )


def downgrade() -> None:
    op.drop_table("profiles")
