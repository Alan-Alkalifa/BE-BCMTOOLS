"""BIANCA: a justification for each upstream and downstream of Part 2b

Asked when its planned capacity is lower, or its MTD longer, than the business function's. The
workbook has one box for the whole sheet (B131); the export writes them all into it.

Revision ID: e7b2c4f9a1d3
Revises: d5a9e3c7f1b6
Create Date: 2026-11-20 13:00:00.000000
"""

import sqlalchemy as sa
from alembic import op

revision = "e7b2c4f9a1d3"
down_revision = "d5a9e3c7f1b6"
branch_labels = None
depends_on = None

TABLE = "bianca_dependencies"
COLUMNS = ("up_justification", "down_justification")


def _columns() -> set[str]:
    inspector = sa.inspect(op.get_bind())
    if TABLE not in inspector.get_table_names():
        return set()
    return {column["name"] for column in inspector.get_columns(TABLE)}


def upgrade():
    columns = _columns()
    for name in COLUMNS:
        if columns and name not in columns:
            op.add_column(TABLE, sa.Column(name, sa.Text(), nullable=True))


def downgrade():
    columns = _columns()
    for name in COLUMNS:
        if name in columns:
            op.drop_column(TABLE, name)
