"""FR-AUTH-6, SAFE-7: add moderator-only flags column on users

Revision ID: b7d3f1a82e09
Revises: a4c8e2f19d03
Create Date: 2026-11-29 16:17:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "b7d3f1a82e09"
down_revision: str | None = "a4c8e2f19d03"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column(
            "flags",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
    )


def downgrade() -> None:
    op.drop_column("users", "flags")
