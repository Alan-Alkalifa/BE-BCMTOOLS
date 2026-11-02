"""ra_locations.org_level: the location's Organisation level, named as the user master's field

Revision ID: a7d2e9c4b1f8
Revises: f5c1d8b3a2e6
Create Date: 2026-11-02 20:00:00.000000

MySQL commits DDL immediately, so every step checks what is already there.
"""

import sqlalchemy as sa
from alembic import op

revision = "a7d2e9c4b1f8"
down_revision = "f5c1d8b3a2e6"
branch_labels = None
depends_on = None

LOCATIONS = "ra_locations"


def _columns() -> set[str]:
    return {column["name"] for column in sa.inspect(op.get_bind()).get_columns(LOCATIONS)}


def upgrade():
    if "org_level" not in _columns():
        op.add_column(LOCATIONS, sa.Column("org_level", sa.String(64), nullable=True))


def downgrade():
    if "org_level" in _columns():
        op.drop_column(LOCATIONS, "org_level")
