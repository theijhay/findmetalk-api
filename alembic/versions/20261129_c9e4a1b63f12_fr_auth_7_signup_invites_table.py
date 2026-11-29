"""FR-AUTH-7: add single-use signup_invites table

Revision ID: c9e4a1b63f12
Revises: b7d3f1a82e09
Create Date: 2026-11-29 16:23:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "c9e4a1b63f12"
down_revision: str | None = "b7d3f1a82e09"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "signup_invites",
        sa.Column("id", sa.UUID(), primary_key=True),
        sa.Column("created_by", sa.UUID(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("code_hash", sa.LargeBinary(), nullable=False, unique=True),
        sa.Column("used_by", sa.UUID(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index(
        "ix_signup_invites_created_by_created_at",
        "signup_invites",
        ["created_by", "created_at", "id"],
    )


def downgrade() -> None:
    op.drop_index("ix_signup_invites_created_by_created_at", table_name="signup_invites")
    op.drop_table("signup_invites")
