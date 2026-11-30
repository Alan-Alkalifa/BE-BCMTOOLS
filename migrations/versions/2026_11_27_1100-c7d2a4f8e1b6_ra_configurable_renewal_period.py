"""Make the RA renewal period configurable per formula version.

Revision ID: c7d2a4f8e1b6
Revises: a7e3c9f1d5b2
Create Date: 2026-11-27 11:00:00
"""

import sqlalchemy as sa
from alembic import op

revision = "c7d2a4f8e1b6"
down_revision = "a7e3c9f1d5b2"
branch_labels = None
depends_on = None


def upgrade():
    columns = {
        column["name"]
        for column in sa.inspect(op.get_bind()).get_columns("ra_formula_versions")
    }
    if "renewal_months" not in columns:
        op.add_column(
            "ra_formula_versions",
            sa.Column("renewal_months", sa.SmallInteger(), nullable=False, server_default="12"),
        )


def downgrade():
    columns = {
        column["name"]
        for column in sa.inspect(op.get_bind()).get_columns("ra_formula_versions")
    }
    if "renewal_months" in columns:
        op.drop_column("ra_formula_versions", "renewal_months")
