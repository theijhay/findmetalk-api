"""FR-AUTH-2 age confirmation and rules/recording notice versions on users

Revision ID: a4c8e2f19d03
Revises: 69faea6703ed
Create Date: 2026-11-29 15:44:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "a4c8e2f19d03"
down_revision: str | None = "69faea6703ed"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("users", sa.Column("age_confirmed_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("users", sa.Column("rules_version_accepted", sa.Text(), nullable=True))
    op.add_column("users", sa.Column("recording_notice_version_accepted", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("users", "recording_notice_version_accepted")
    op.drop_column("users", "rules_version_accepted")
    op.drop_column("users", "age_confirmed_at")
