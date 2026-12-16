"""How RA works, and an RA signer's sub-directorate

- ra_formula_versions.how_ra_works_en: the Details tab's side card "How RA works", per
  configuration version like the other texts of Statements and notes (empty: the default).
- ra_signoffs.sub_directorate: the signer's Sub Directorate from their profile, copied when
  they are picked, as SCCA keeps `sub_dir`, and printed on the report.

Expand only: two nullable columns.

Revision ID: 07b9468e1ab3
Revises: 76b2addc59b6
Create Date: 2026-12-16 09:00:00.000000
"""

import sqlalchemy as sa
from alembic import op

revision = "07b9468e1ab3"
down_revision = "76b2addc59b6"
branch_labels = None
depends_on = None

COLUMNS = (
    ("ra_formula_versions", "how_ra_works_en", sa.Text()),
    ("ra_signoffs", "sub_directorate", sa.String(length=255)),
)


def _has_column(table: str, column: str) -> bool | None:
    """None without the table (nothing to change)."""
    inspector = sa.inspect(op.get_bind())
    if table not in set(inspector.get_table_names()):
        return None
    return column in {item["name"] for item in inspector.get_columns(table)}


def upgrade():
    for table, column, kind in COLUMNS:
        if _has_column(table, column) is False:
            op.add_column(table, sa.Column(column, kind, nullable=True))


def downgrade():
    for table, column, _kind in COLUMNS:
        if _has_column(table, column):
            op.drop_column(table, column)
