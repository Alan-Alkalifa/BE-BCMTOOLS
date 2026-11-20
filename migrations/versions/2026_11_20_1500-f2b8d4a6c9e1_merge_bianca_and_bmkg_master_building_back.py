"""Merge the BIANCA head and the BMKG alert radius head; Master building is its own menu again

Both branches were developed in parallel, so Alembic saw two heads.

Administration > Master data (/masterdata, migration e7d1b4f9a6c2) is dropped: Master building is
its own item again (Administration > Master building, /admin/buildings, `sites.master`), as on
DEV-BCMTOOLS. Its menu is put back by `flask rbac sync`, which runs after the migrations and adds
the menus that are missing; this removes the Master data menu and its permission.

Revision ID: f2b8d4a6c9e1
Revises: e7b2c4f9a1d3, e8a2c6f0b4d9
Create Date: 2026-11-20 15:00:00.000000
"""

import sqlalchemy as sa
from alembic import op

revision = "f2b8d4a6c9e1"
down_revision = ("e7b2c4f9a1d3", "e8a2c6f0b4d9")
branch_labels = None
depends_on = None

MENU = "admin.masterdata"
PERMISSION = "masterdata.access"


def upgrade() -> None:
    conn = op.get_bind()
    tables = set(sa.inspect(conn).get_table_names())
    if "menus" in tables:
        conn.execute(sa.text("DELETE FROM menus WHERE code = :c"), {"c": MENU})
    if {"permissions", "role_permissions"} <= tables:
        found = conn.execute(
            sa.text("SELECT id FROM permissions WHERE code = :c"), {"c": PERMISSION}
        ).scalar()
        if found:
            conn.execute(
                sa.text("DELETE FROM role_permissions WHERE permission_id = :p"), {"p": found}
            )
            conn.execute(sa.text("DELETE FROM permissions WHERE id = :p"), {"p": found})
    if "users" in tables:
        conn.execute(sa.text("UPDATE users SET permissions_version = permissions_version + 1"))


def downgrade() -> None:
    pass
