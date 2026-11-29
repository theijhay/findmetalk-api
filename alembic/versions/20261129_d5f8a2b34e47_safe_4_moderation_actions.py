"""SAFE-4: create moderation_actions table

Revision ID: d5f8a2b34e47
Revises: c4e7f9a12d36
Create Date: 2026-11-29 18:05:00.000000+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "d5f8a2b34e47"
down_revision: str | Sequence[str] | None = "c4e7f9a12d36"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "moderation_actions",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("action", sa.String(length=16), nullable=False),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "report_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("reports.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "moderator_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("reason", sa.String(length=1000), nullable=False),
        sa.Column("ends_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.CheckConstraint(
            "action IN ('dismiss', 'warn', 'suspend', 'ban', 'escalate')",
            name="ck_moderation_actions_action",
        ),
    )
    op.create_index("ix_moderation_actions_user_created", "moderation_actions", ["user_id", "created_at"])


def downgrade() -> None:
    op.drop_index("ix_moderation_actions_user_created", table_name="moderation_actions")
    op.drop_table("moderation_actions")
