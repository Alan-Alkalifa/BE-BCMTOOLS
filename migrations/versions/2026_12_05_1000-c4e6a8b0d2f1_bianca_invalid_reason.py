"""BIA: the reason a running BIA became invalid after an organization change (D19)

- bianca_assessments.invalid_reason: the change that renamed, moved or closed the BIA's unit.
  `status` is a String(20) already, so `invalid` needs no schema change; existing BIAs keep the
  column empty.

Revision ID: c4e6a8b0d2f1
Revises: a3bd7dae1d24
Create Date: 2026-12-05 10:00:00.000000

MySQL commits DDL immediately, so the step checks what is already there.
"""

import sqlalchemy as sa
from alembic import op

revision = "c4e6a8b0d2f1"
down_revision = "a3bd7dae1d24"
branch_labels = None
depends_on = None

TABLE = "bianca_assessments"
COLUMN = "invalid_reason"


def _columns() -> set[str]:
    return {column["name"] for column in sa.inspect(op.get_bind()).get_columns(TABLE)}


def upgrade() -> None:
    if COLUMN not in _columns():
        op.add_column(TABLE, sa.Column(COLUMN, sa.Text(), nullable=True))


def downgrade() -> None:
    # Safe only before any BIA was made invalid: the reason of those BIAs would be lost.
    if COLUMN in _columns():
        op.drop_column(TABLE, COLUMN)
