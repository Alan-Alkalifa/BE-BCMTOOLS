"""The building map moves to /sites/map

- menus: Sites > Building map (`locations.map`) opens /sites/map instead of /locations/map,
  unless an admin changed its route. /locations/map still redirects there.

Revision ID: c4a8e2f6b0d3
Revises: b9f3a7d1e5c8
Create Date: 2026-11-25 09:00:00.000000
"""

import sqlalchemy as sa
from alembic import op

revision = "c4a8e2f6b0d3"
down_revision = "b9f3a7d1e5c8"
branch_labels = None
depends_on = None

CODE, OLD, NEW = "locations.map", "/locations/map", "/sites/map"


def _move(before, after):
    if "menus" not in sa.inspect(op.get_bind()).get_table_names():
        return
    op.get_bind().execute(
        sa.text("UPDATE menus SET route = :after WHERE code = :code AND route = :before"),
        {"after": after, "code": CODE, "before": before},
    )


def upgrade():
    _move(OLD, NEW)


def downgrade():
    _move(NEW, OLD)
