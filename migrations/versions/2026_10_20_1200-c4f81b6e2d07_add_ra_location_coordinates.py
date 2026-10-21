"""add ra location coordinates (map pin)

Revision ID: c4f81b6e2d07
Revises: b7d2e94c1a35
Create Date: 2026-10-20 12:00:00.000000

The building's (or branch's) pin on the map lives on the location, shared by every RA cycle.
Additive and idempotent: MySQL commits DDL immediately, so a re-run skips columns that exist.
"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = 'c4f81b6e2d07'
down_revision = 'b7d2e94c1a35'
branch_labels = None
depends_on = None

COLUMNS = ("latitude", "longitude")


def _columns() -> set[str]:
    return {column["name"] for column in sa.inspect(op.get_bind()).get_columns("ra_locations")}


def upgrade():
    existing = _columns()
    for name in COLUMNS:
        if name not in existing:
            op.add_column("ra_locations", sa.Column(name, sa.Numeric(9, 6), nullable=True))


def downgrade():
    existing = _columns()
    for name in COLUMNS:
        if name in existing:
            op.drop_column("ra_locations", name)
