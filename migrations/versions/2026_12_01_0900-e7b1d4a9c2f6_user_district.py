"""District (kecamatan) of a user

users.district: from the HR file's optional District (or Kecamatan) column, shown with the
user's town or city and province, and one of the user search's filters. Empty until HR sends
the column.

Revision ID: e7b1d4a9c2f6
Revises: a8c2e4f6b0d1
Create Date: 2026-12-01 09:00:00

MySQL commits DDL immediately, so each step checks what is already there. The downgrade drops
the column and the districts in it; an HR import fills them again.
"""

import sqlalchemy as sa
from alembic import op

revision = "e7b1d4a9c2f6"
down_revision = "a8c2e4f6b0d1"
branch_labels = None
depends_on = None

TABLE = "users"
COLUMN = "district"


def _has_column() -> bool:
    return any(col["name"] == COLUMN for col in sa.inspect(op.get_bind()).get_columns(TABLE))


def upgrade():
    if not _has_column():
        op.add_column(TABLE, sa.Column(COLUMN, sa.String(128), nullable=True))


def downgrade():
    if _has_column():
        op.drop_column(TABLE, COLUMN)
