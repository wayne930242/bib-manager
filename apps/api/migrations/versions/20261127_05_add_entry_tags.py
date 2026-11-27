"""Add free-form tags to bibliography entries.

Existing entries start with no tags; the backfill is a separate, reviewed
data change (scripts/backfill_tags_fields.py).

Revision ID: 20261127_05
Revises: 20261120_04
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20261127_05"
down_revision: str | Sequence[str] | None = "20261120_04"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("entries") as batch_op:
        batch_op.add_column(sa.Column("tags", sa.JSON(), nullable=True))

    entries = sa.table("entries", sa.column("tags", sa.JSON()))
    op.execute(entries.update().values(tags=[]))

    with op.batch_alter_table("entries") as batch_op:
        batch_op.alter_column("tags", existing_type=sa.JSON(), nullable=False)


def downgrade() -> None:
    with op.batch_alter_table("entries") as batch_op:
        batch_op.drop_column("tags")
