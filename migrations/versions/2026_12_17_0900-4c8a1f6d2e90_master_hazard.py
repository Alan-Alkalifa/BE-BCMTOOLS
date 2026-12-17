"""Master data > Master hazard: the hazard BMKG's earthquakes count as
(ra_settings.quake_hazard; empty keeps the hazard named for earthquakes), and the menu item
between Master building and Historical data (`ra.config.view`).

Expand only: one nullable column, one menu row, Historical data's menu order.

Revision ID: 4c8a1f6d2e90
Revises: 07b9468e1ab3
Create Date: 2026-12-17 09:00:00
"""

import sqlalchemy as sa
from alembic import op

revision = "4c8a1f6d2e90"
down_revision = "07b9468e1ab3"
branch_labels = None
depends_on = None

TABLE, COLUMN = "ra_settings", "quake_hazard"
MENU, AFTER = "masterdata.hazards", "masterdata.historical_data"


def _has_column() -> bool:
    return COLUMN in {item["name"] for item in sa.inspect(op.get_bind()).get_columns(TABLE)}


def upgrade():
    if not _has_column():
        op.add_column(TABLE, sa.Column(COLUMN, sa.String(8), nullable=True))
    conn = op.get_bind()
    conn.execute(sa.text("UPDATE menus SET sort_order = 32 WHERE code = :menu"), {"menu": AFTER})
    conn.execute(
        sa.text(
            "INSERT INTO menus"
            " (code, label, icon, route, parent_id, sort_order, permission_id, is_active)"
            " SELECT :menu, 'Master hazard', 'i-lucide-triangle-alert',"
            "  '/masterdata/hazards', parent.id, 31, perm.id, 1"
            " FROM menus parent, permissions perm"
            " WHERE parent.code = 'admin.masterdata' AND perm.code = 'ra.config.view'"
            " AND NOT EXISTS (SELECT 1 FROM menus WHERE code = :menu)"
        ),
        {"menu": MENU},
    )
    conn.execute(sa.text("UPDATE users SET permissions_version = permissions_version + 1"))


def downgrade():
    conn = op.get_bind()
    conn.execute(sa.text("DELETE FROM menus WHERE code = :menu"), {"menu": MENU})
    conn.execute(sa.text("UPDATE menus SET sort_order = 31 WHERE code = :menu"), {"menu": AFTER})
    conn.execute(sa.text("UPDATE users SET permissions_version = permissions_version + 1"))
    if _has_column():
        op.drop_column(TABLE, COLUMN)
