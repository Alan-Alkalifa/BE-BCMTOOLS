"""BIANCA: an additional phone number for the BCM Coordinator

Filled only when the number in the Phone box no longer works (web form; the BIA workbook has no
box for it).

Revision ID: b3d7e1f5a9c2
Revises: a1e6c3d8f2b7
Create Date: 2026-11-19 16:00:00.000000
"""

import sqlalchemy as sa
from alembic import op

revision = "b3d7e1f5a9c2"
down_revision = "a1e6c3d8f2b7"
branch_labels = None
depends_on = None

TABLE = "bianca_assessments"
COLUMN = "bcm_coordinator_phone_2"


def _columns() -> set[str]:
    inspector = sa.inspect(op.get_bind())
    if TABLE not in inspector.get_table_names():
        return set()
    return {column["name"] for column in inspector.get_columns(TABLE)}


def upgrade():
    columns = _columns()
    if columns and COLUMN not in columns:
        op.add_column(TABLE, sa.Column(COLUMN, sa.String(64), nullable=True))


def downgrade():
    if COLUMN in _columns():
        op.drop_column(TABLE, COLUMN)
