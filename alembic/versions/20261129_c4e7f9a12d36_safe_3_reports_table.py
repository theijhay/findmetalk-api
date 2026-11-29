"""SAFE-3: create reports table

Revision ID: c4e7f9a12d36
Revises: b9d4e6f83c25
Create Date: 2026-11-29 17:55:00.000000+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "c4e7f9a12d36"
down_revision: str | Sequence[str] | None = "b9d4e6f83c25"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "reports",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "reporter_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "reported_user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("reason", sa.String(length=32), nullable=False),
        sa.Column("priority", sa.String(length=16), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False, server_default=sa.text("'open'")),
        sa.Column("note", sa.String(length=1000), nullable=True),
        sa.Column("call_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("circle_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("photo_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "resolved_by",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.CheckConstraint("reporter_id <> reported_user_id", name="ck_reports_not_self"),
        sa.CheckConstraint(
            "reason IN ('harassment', 'sexual_content', 'hate', 'scam', 'underage', "
            "'self_harm_concern', 'other')",
            name="ck_reports_reason",
        ),
        sa.CheckConstraint("priority IN ('normal', 'high')", name="ck_reports_priority"),
        sa.CheckConstraint("status IN ('open', 'reviewed', 'dismissed', 'actioned')", name="ck_reports_status"),
    )
    op.create_index("ix_reports_reported_created", "reports", ["reported_user_id", "created_at"])
    op.create_index("ix_reports_status_priority_created", "reports", ["status", "priority", "created_at"])


def downgrade() -> None:
    op.drop_index("ix_reports_status_priority_created", table_name="reports")
    op.drop_index("ix_reports_reported_created", table_name="reports")
    op.drop_table("reports")
