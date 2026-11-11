"""Disasters live at /disasters: the Location menus Disasters and Disaster guidebook

The frontend pages moved from /crises to /disasters (/crises/guidebook to
/disasters/guidebook); the old links still redirect there. A route an admin changed is kept.
API paths (/api/ra/crises) stay.

Revision ID: f5b9d3a7c2e1
Revises: e4a8c2f6b9d1
Create Date: 2026-11-11 15:00:00.000000
"""

import sqlalchemy as sa
from alembic import op

revision = "f5b9d3a7c2e1"
down_revision = "e4a8c2f6b9d1"
branch_labels = None
depends_on = None

# (menu code, old route, new route)
ROUTES = (
    ("locations.crises", "/crises", "/disasters"),
    ("locations.guidebook", "/crises/guidebook", "/disasters/guidebook"),
)


def _move(forward: bool) -> None:
    conn = op.get_bind()
    if "menus" not in set(sa.inspect(conn).get_table_names()):
        return
    for code, old, new in ROUTES:
        before, after = (old, new) if forward else (new, old)
        conn.execute(
            sa.text("UPDATE menus SET route = :after WHERE code = :code AND route = :before"),
            {"code": code, "before": before, "after": after},
        )


def upgrade():
    _move(forward=True)


def downgrade():
    _move(forward=False)
