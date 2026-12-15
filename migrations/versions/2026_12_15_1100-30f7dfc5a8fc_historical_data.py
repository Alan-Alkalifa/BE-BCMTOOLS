"""Master data > Historical data: every column of BNPB's DIBI table kept on ra_past_disasters
(typed, plus the record as BNPB sent it in `source_row`), and the menu item after Master
building (`ra.config.view`).

Expand only: new nullable columns, nothing renamed or dropped. `houses_damaged` stays, filled
as the total of the three house damage counts. The new columns stay empty until each year is
read again: run `flask ra sync-dibi --all-years` once after this migration.

Revision ID: 30f7dfc5a8fc
Revises: bd779ff0e493
Create Date: 2026-12-15 11:00:00
"""

import sqlalchemy as sa
from alembic import op

revision = "30f7dfc5a8fc"
down_revision = "bd779ff0e493"
branch_labels = None
depends_on = None

TABLE = "ra_past_disasters"
COLUMNS = (
    sa.Column("week", sa.Integer()),
    sa.Column("month", sa.Integer()),
    sa.Column("province_code", sa.String(16)),
    sa.Column("kind_code", sa.String(16)),
    sa.Column("event_share", sa.Numeric(10, 4)),
    sa.Column("houses_heavy", sa.Integer()),
    sa.Column("houses_moderate", sa.Integer()),
    sa.Column("houses_light", sa.Integer()),
    sa.Column("houses_flooded", sa.Integer()),
    sa.Column("schools_damaged", sa.Integer()),
    sa.Column("worship_damaged", sa.Integer()),
    sa.Column("health_damaged", sa.Integer()),
    sa.Column("offices_damaged", sa.Integer()),
    sa.Column("bridges_damaged", sa.Integer()),
    sa.Column("source_row", sa.JSON()),
)
MENU = "masterdata.historical_data"


def upgrade():
    conn = op.get_bind()
    have = {column["name"] for column in sa.inspect(conn).get_columns(TABLE)}
    for column in COLUMNS:
        if column.name not in have:
            op.add_column(TABLE, column.copy())
    conn.execute(
        sa.text(
            "INSERT INTO menus"
            " (code, label, icon, route, parent_id, sort_order, permission_id, is_active)"
            " SELECT :menu, 'Historical data', 'i-lucide-history',"
            "  '/masterdata/historical-data', parent.id, 31, perm.id, 1"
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
    conn.execute(sa.text("UPDATE users SET permissions_version = permissions_version + 1"))
    have = {column["name"] for column in sa.inspect(conn).get_columns(TABLE)}
    for column in reversed(COLUMNS):
        if column.name in have:
            op.drop_column(TABLE, column.name)
