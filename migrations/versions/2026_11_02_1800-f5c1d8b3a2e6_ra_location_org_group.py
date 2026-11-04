"""ra_locations.org_group: the location's Group, named as the user master's HR field

A branch's Group is its area, filled in here (its Sub Directorate is already its region).

Revision ID: f5c1d8b3a2e6
Revises: e4b9c2a7f1d3
Create Date: 2026-11-02 18:00:00.000000

MySQL commits DDL immediately, so every step checks what is already there.
"""

import sqlalchemy as sa
from alembic import op

revision = "f5c1d8b3a2e6"
down_revision = "e4b9c2a7f1d3"
branch_labels = None
depends_on = None

LOCATIONS = "ra_locations"


def _columns() -> set[str]:
    return {column["name"] for column in sa.inspect(op.get_bind()).get_columns(LOCATIONS)}


def upgrade():
    if "org_group" not in _columns():
        op.add_column(LOCATIONS, sa.Column("org_group", sa.String(255), nullable=True))
    op.get_bind().execute(
        sa.text(
            "UPDATE ra_locations SET org_group = area"
            " WHERE kind = 'branch' AND org_group IS NULL AND area IS NOT NULL"
        )
    )


def downgrade():
    if "org_group" in _columns():
        op.drop_column(LOCATIONS, "org_group")
