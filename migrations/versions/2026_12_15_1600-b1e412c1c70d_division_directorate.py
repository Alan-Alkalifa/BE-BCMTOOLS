"""A division of RA configuration has a directorate

ra_version_divisions.directorate: the directorate of each division, per configuration version
like its other fields (RA configuration > Divisions). The units of a building that pick the
division take it. Empty on the divisions from before: BCM chooses it when editing them, and a
version with a division without one is not published. Expand only: one nullable column.

Revision ID: b1e412c1c70d
Revises: 4e696b0f0370
Create Date: 2026-12-15 16:00:00.000000
"""

import sqlalchemy as sa
from alembic import op

revision = "b1e412c1c70d"
down_revision = "4e696b0f0370"
branch_labels = None
depends_on = None

TABLE = "ra_version_divisions"
COLUMN = "directorate"


def _has_column() -> bool | None:
    """None without the table (nothing to change)."""
    inspector = sa.inspect(op.get_bind())
    if TABLE not in set(inspector.get_table_names()):
        return None
    return COLUMN in {column["name"] for column in inspector.get_columns(TABLE)}


def upgrade():
    if _has_column() is False:
        op.add_column(TABLE, sa.Column(COLUMN, sa.String(length=255), nullable=True))


def downgrade():
    if _has_column():
        op.drop_column(TABLE, COLUMN)
