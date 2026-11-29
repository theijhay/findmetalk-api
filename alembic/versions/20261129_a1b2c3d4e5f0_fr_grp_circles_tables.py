"""FR-GRP-1, FR-GRP-4: create circles and circle_members tables

Revision ID: a1b2c3d4e5f0
Revises: f7b2c4d56e69
Create Date: 2026-11-29 18:38:00.000000+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "a1b2c3d4e5f0"
down_revision: str | Sequence[str] | None = "f7b2c4d56e69"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "circles",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("type", sa.String(length=16), nullable=False),
        sa.Column("title", sa.String(length=40), nullable=True),
        sa.Column("language", sa.String(length=16), nullable=False),
        sa.Column("state", sa.String(length=16), nullable=False, server_default=sa.text("'active'")),
        sa.Column(
            "host_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("max_size", sa.Integer(), nullable=False),
        sa.Column("room_name", sa.Text(), nullable=False, unique=True),
        sa.Column("recorded", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("type IN ('open', 'private')", name="ck_circles_type"),
        sa.CheckConstraint("state IN ('forming', 'active', 'locked', 'ended')", name="ck_circles_state"),
        sa.CheckConstraint("max_size >= 3 AND max_size <= 50", name="ck_circles_max_size"),
    )
    op.create_index("ix_circles_host_id", "circles", ["host_id"])
    op.create_index("ix_circles_type_state_lang", "circles", ["type", "state", "language"])

    op.create_table(
        "circle_members",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "circle_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("circles.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("role", sa.String(length=16), nullable=False),
        sa.Column("muted", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column(
            "joined_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column("left_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("removed_by_host", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.CheckConstraint("role IN ('host', 'member')", name="ck_circle_members_role"),
    )
    op.create_index("ix_circle_members_circle_active", "circle_members", ["circle_id", "left_at"])
    op.create_index("ix_circle_members_user_active", "circle_members", ["user_id", "left_at"])


def downgrade() -> None:
    op.drop_index("ix_circle_members_user_active", table_name="circle_members")
    op.drop_index("ix_circle_members_circle_active", table_name="circle_members")
    op.drop_table("circle_members")
    op.drop_index("ix_circles_type_state_lang", table_name="circles")
    op.drop_index("ix_circles_host_id", table_name="circles")
    op.drop_table("circles")
