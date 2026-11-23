"""BIANCA: an additional phone number for the Alternate BCM Coordinator

Filled only when the number in the Phone box no longer works (web form; the BIA workbook has no
box for it).

Revision ID: d5a9e3c7f1b6
Revises: c8f2a5d1e7b4
Create Date: 2026-11-20 01:00:00.000000
"""

import sqlalchemy as sa
from alembic import op

revision = "d5a9e3c7f1b6"
down_revision = "c8f2a5d1e7b4"
branch_labels = None
depends_on = None

TABLE = "bianca_assessments"
COLUMN = "bcm_alternate_phone_2"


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
