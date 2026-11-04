"""ra_locations.region_description: a branch's own words for its region

- Column region_description (free text, up to 255): shown below the branch name on the
  building form; the Excel import fills it from the Cabang workbook's "Nama Region Cabang".

Revision ID: f3a8d1c6b2e9
Revises: e4b7c2a9d6f1
Create Date: 2026-11-04 12:00:00.000000

MySQL commits DDL immediately, so every step checks what is already there.
"""

import sqlalchemy as sa
from alembic import op

revision = "f3a8d1c6b2e9"
down_revision = "e4b7c2a9d6f1"
branch_labels = None
depends_on = None

TABLE = "ra_locations"
COLUMN = "region_description"


def _columns() -> set[str]:
    return {column["name"] for column in sa.inspect(op.get_bind()).get_columns(TABLE)}


def upgrade():
    if COLUMN not in _columns():
        op.add_column(TABLE, sa.Column(COLUMN, sa.String(255), nullable=True))


def downgrade():
    if COLUMN in _columns():
        op.drop_column(TABLE, COLUMN)
