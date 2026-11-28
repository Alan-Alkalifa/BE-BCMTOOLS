"""Administration > BIA configuration becomes a group with a submenu per section

- The menu `admin.bianca-config` was a page (/admin/bianca-config). It becomes a group: no route,
  no permission (a group shows when one of its submenus does). Its submenus, one per tab of the
  page (`bianca_config.<tab>`, route /admin/bianca-config?tab=<tab>), are added by
  `flask rbac sync`, which runs after the migrations (app/migrate.py).
- Only a menu still pointing at the page is changed: an administrator's own route is kept.

Revision ID: c6e8f0b2d4a7
Revises: b5d7e9a1c3f6
Create Date: 2026-11-26 11:00:00
"""

import sqlalchemy as sa
from alembic import op

revision = "c6e8f0b2d4a7"
down_revision = "b5d7e9a1c3f6"
branch_labels = None
depends_on = None


def upgrade():
    op.get_bind().execute(
        sa.text(
            "UPDATE menus SET route = NULL, permission_id = NULL"
            " WHERE code = 'admin.bianca-config' AND route = '/admin/bianca-config'"
        )
    )


def downgrade():
    conn = op.get_bind()
    conn.execute(sa.text(r"DELETE FROM menus WHERE code LIKE 'bianca\_config.%'"))
    conn.execute(
        sa.text(
            "UPDATE menus SET route = '/admin/bianca-config', permission_id ="
            " (SELECT id FROM (SELECT id FROM permissions WHERE code = 'bianca.config.view') p)"
            " WHERE code = 'admin.bianca-config' AND route IS NULL"
        )
    )
