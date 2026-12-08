"""BCP > Monitoring for every BCP user (bug report 4 Dec 2026)

As BIA Monitoring: the BCP > Monitoring menu asks for bcp.access instead of bcp.monitor, and what
each user sees is scoped by the service (bcp.view_all every BCP, bcp.monitor one's own
directorate, others the BCPs they take part in). `flask rbac sync` keeps the permission of a menu
that already exists, so this points the existing menu at bcp.access.

Revision ID: e3a5c7e9b1d3
Revises: b9d1f3a5c7e0
Create Date: 2026-12-04 17:00:00
"""

import sqlalchemy as sa
from alembic import op

revision = "e3a5c7e9b1d3"
down_revision = "b9d1f3a5c7e0"
branch_labels = None
depends_on = None

MENU = "bcp.monitoring"


def _point_menu(code: str) -> None:
    conn = op.get_bind()
    conn.execute(
        sa.text(
            "UPDATE menus SET permission_id = (SELECT id FROM permissions WHERE code = :code)"
            " WHERE code = :menu"
        ),
        {"code": code, "menu": MENU},
    )
    conn.execute(sa.text("UPDATE users SET permissions_version = permissions_version + 1"))


def upgrade():
    _point_menu("bcp.access")


def downgrade():
    _point_menu("bcp.monitor")
