"""The building approver signs first; the card about it has its own text

ra_formula_versions.building_pending_note_en: the text of the card on an RA whose building
waits for approval (RA configuration > Statements and notes). NULL uses the default.
The step order needs no data change: the building_pending steps are put first when read.

Revision ID: a6c1e8b4d2f7
Revises: f5b9d3a7c2e1
Create Date: 2026-11-11 18:00:00.000000
"""

import sqlalchemy as sa
from alembic import op

revision = "a6c1e8b4d2f7"
down_revision = "f5b9d3a7c2e1"
branch_labels = None
depends_on = None

TABLE = "ra_formula_versions"
COLUMN = "building_pending_note_en"


def _has_column() -> bool | None:
    """None without the table (nothing to change)."""
    inspector = sa.inspect(op.get_bind())
    if TABLE not in set(inspector.get_table_names()):
        return None
    return COLUMN in {column["name"] for column in inspector.get_columns(TABLE)}


def upgrade():
    if _has_column() is False:
        op.add_column(TABLE, sa.Column(COLUMN, sa.Text(), nullable=True))


def downgrade():
    if _has_column():
        op.drop_column(TABLE, COLUMN)
