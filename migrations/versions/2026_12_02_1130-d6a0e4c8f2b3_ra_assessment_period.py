"""RA assessment period: when New building and Annual review RAs can be started

- ra_settings.assessment_period: a JSON object per module (head_office, branch) with the
  limit (off by default), Dates or Quarters, the dates, "repeat every year" and the quarters;
  the branch can use the head office's (RA configuration > Assessment period). Null: the limit
  is off, so nothing changes until an administrator turns it on.

Revision ID: d6a0e4c8f2b3
Revises: c5f9d3b7e1a2
Create Date: 2026-12-02 11:30:00

MySQL commits DDL immediately, so the step checks what is already there. The downgrade drops
the column (the settings are lost; every RA can be started at any time again).
"""

import sqlalchemy as sa
from alembic import op

revision = "d6a0e4c8f2b3"
down_revision = "c5f9d3b7e1a2"
branch_labels = None
depends_on = None

TABLE = "ra_settings"
COLUMN = "assessment_period"


def _has_column() -> bool:
    inspector = sa.inspect(op.get_bind())
    return TABLE in inspector.get_table_names() and COLUMN in {
        column["name"] for column in inspector.get_columns(TABLE)
    }


def upgrade():
    if not _has_column():
        op.add_column(TABLE, sa.Column(COLUMN, sa.JSON(), nullable=True))


def downgrade():
    if _has_column():
        op.drop_column(TABLE, COLUMN)
