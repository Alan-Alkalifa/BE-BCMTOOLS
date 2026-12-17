"""Historical data moves to RA HO and RA Branch (after Approval, `ra.access` /
`ra_branch.access`); Master data > Historical data and Master data > Master hazard are switched
off (Master hazard is now RA configuration > Hazards and guides > Data sources).

Expand only: two menu rows added, two switched off.

Revision ID: 9b2e5d7a1c34
Revises: 4c8a1f6d2e90
Create Date: 2026-12-17 15:00:00
"""

import sqlalchemy as sa
from alembic import op

revision = "9b2e5d7a1c34"
down_revision = "4c8a1f6d2e90"
branch_labels = None
depends_on = None

OLD = ("masterdata.hazards", "masterdata.historical_data")
NEW = (
    ("ra.historical_data", "ra", "/ra/historical-data", "ra.access"),
    ("ra_branch.historical_data", "ra_branch", "/ra-branch/historical-data", "ra_branch.access"),
)


def _switch(conn, active: int) -> None:
    for menu in OLD:
        conn.execute(
            sa.text("UPDATE menus SET is_active = :active WHERE code = :menu"),
            {"active": active, "menu": menu},
        )


def upgrade():
    conn = op.get_bind()
    for menu, group, route, permission in NEW:
        conn.execute(
            sa.text(
                "INSERT INTO menus"
                " (code, label, icon, route, parent_id, sort_order, permission_id, is_active)"
                " SELECT :menu, 'Historical data', 'i-lucide-history', :route, parent.id, 35,"
                "  perm.id, 1"
                " FROM menus parent, permissions perm"
                " WHERE parent.code = :parent AND perm.code = :permission"
                " AND NOT EXISTS (SELECT 1 FROM menus WHERE code = :menu)"
            ),
            {"menu": menu, "parent": group, "route": route, "permission": permission},
        )
    _switch(conn, 0)
    conn.execute(sa.text("UPDATE users SET permissions_version = permissions_version + 1"))


def downgrade():
    conn = op.get_bind()
    for menu, *_ in NEW:
        conn.execute(sa.text("DELETE FROM menus WHERE code = :menu"), {"menu": menu})
    _switch(conn, 1)
    conn.execute(sa.text("UPDATE users SET permissions_version = permissions_version + 1"))
