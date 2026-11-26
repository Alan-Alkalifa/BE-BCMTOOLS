"""Hyspace in a building: whether it has one, and its floor and capacity

- ra_locations: hyspace_available (false), hyspace_floor and hyspace_capacity (Building details,
  "Hyspace Available?"; the floor and capacity are required with it and cleared without it).

Revision ID: c2d6f0a4b8e1
Revises: b1c5e9a3d7f2
Create Date: 2026-11-23 13:00:00.000000

MySQL commits DDL immediately, so every step checks what is already there.
"""

import sqlalchemy as sa
from alembic import op

revision = "c2d6f0a4b8e1"
down_revision = "b1c5e9a3d7f2"
branch_labels = None
depends_on = None

TABLE = "ra_locations"
COLUMNS = (
    ("hyspace_available", sa.Boolean(), {"nullable": False, "server_default": "0"}),
    ("hyspace_floor", sa.String(100), {"nullable": True}),
    ("hyspace_capacity", sa.Integer(), {"nullable": True}),
)


def _columns() -> set[str]:
    return {column["name"] for column in sa.inspect(op.get_bind()).get_columns(TABLE)}


def upgrade():
    have = _columns()
    for name, kind, options in COLUMNS:
        if name not in have:
            op.add_column(TABLE, sa.Column(name, kind, **options))


def downgrade():
    have = _columns()
    for name, _kind, _options in reversed(COLUMNS):
        if name in have:
            op.drop_column(TABLE, name)
