"""FR-RECENT-1..3: create recents table

Revision ID: e6a1b3c45f58
Revises: d5f8a2b34e47
Create Date: 2026-11-29 18:25:00.000000+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "e6a1b3c45f58"
down_revision: str | Sequence[str] | None = "d5f8a2b34e47"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "recents",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "other_user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "call_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("calls.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("last_call_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("user_id", "other_user_id", name="uq_recents_user_other"),
        sa.CheckConstraint("user_id <> other_user_id", name="ck_recents_not_self"),
    )
    op.create_index("ix_recents_user_last_call", "recents", ["user_id", "last_call_at"])


def downgrade() -> None:
    op.drop_index("ix_recents_user_last_call", table_name="recents")
    op.drop_table("recents")
