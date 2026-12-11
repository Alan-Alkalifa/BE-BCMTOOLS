"""ra_locations.evacuee_allowance: how many evacuees from other buildings a building can receive

Nullable, no default: empty means not set (the building receives nobody). Expand only.

Revision ID: e2b4d6f8a0c3
Revises: d8f0b2c4e6a1
Create Date: 2026-12-10 16:00:00.000000

MySQL commits DDL immediately, so the column is added only when it isn't there yet.
"""

import sqlalchemy as sa
from alembic import op

revision = "e2b4d6f8a0c3"
down_revision = "d8f0b2c4e6a1"
branch_labels = None
depends_on = None

TABLE = "ra_locations"
COLUMN = "evacuee_allowance"


def _columns() -> set[str]:
    return {column["name"] for column in sa.inspect(op.get_bind()).get_columns(TABLE)}


def upgrade():
    if COLUMN not in _columns():
        op.add_column(TABLE, sa.Column(COLUMN, sa.Integer(), nullable=True))


def downgrade():
    if COLUMN in _columns():
        op.drop_column(TABLE, COLUMN)
