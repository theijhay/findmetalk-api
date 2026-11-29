"""FR-CALL-1 to FR-CALL-4: create call_requests table

Revision ID: f1b8d6e34a59
Revises: e5a9c3d12f48
Create Date: 2026-11-29 17:05:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "f1b8d6e34a59"
down_revision: str | None = "e5a9c3d12f48"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "call_requests",
        sa.Column("id", sa.UUID(), primary_key=True),
        sa.Column("caller_id", sa.UUID(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("callee_id", sa.UUID(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("state", sa.Text(), nullable=False),
        sa.Column("source", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "state IN ('ringing', 'accepted', 'skipped', 'expired', 'cancelled', 'failed')",
            name="ck_call_requests_state",
        ),
        sa.CheckConstraint(
            "source IN ('browse', 'quick_match', 'recents')",
            name="ck_call_requests_source",
        ),
    )
    op.create_index("ix_call_requests_caller_id", "call_requests", ["caller_id"])
    op.create_index("ix_call_requests_callee_id", "call_requests", ["callee_id"])


def downgrade() -> None:
    op.drop_index("ix_call_requests_callee_id", table_name="call_requests")
    op.drop_index("ix_call_requests_caller_id", table_name="call_requests")
    op.drop_table("call_requests")
