"""BCP: the bcp.reminders.manage permission

- `bcp.reminders.manage`: change the BCP reminder, escalation and renewal-notice rules
  (Administration > BCP configuration > Reminders and escalation) and run them now. Before, the
  tab and its endpoints asked for `bcp.approval.manage`, which BCM management also holds (for the
  approval board); as in BIA, only BCM admin changes the reminder rules.
- Grants it to bcm_admin (the Administrator holds every permission through `flask rbac sync`),
  and points the tab's submenu at it, as services/admin/rbac does for a new database.

Revision ID: d2f4a6c8e0b1
Revises: a8c2e4f6b0d1
Create Date: 2026-12-01 14:30:00
"""

import sqlalchemy as sa
from alembic import op

revision = "d2f4a6c8e0b1"
down_revision = "a8c2e4f6b0d1"
branch_labels = None
depends_on = None

CODE = "bcp.reminders.manage"
OLD = "bcp.approval.manage"
DESCRIPTION = "Change the BCP reminder, escalation and renewal-notice rules, and run them now"
ROLES = ("bcm_admin",)
MENU = "bcp_config.reminders"


def _point_menu(conn, code: str) -> None:
    conn.execute(
        sa.text(
            "UPDATE menus SET permission_id = (SELECT id FROM permissions WHERE code = :code)"
            " WHERE code = :menu"
        ),
        {"code": code, "menu": MENU},
    )


def upgrade():
    conn = op.get_bind()
    conn.execute(
        sa.text(
            "INSERT INTO permissions (code, module, description)"
            " SELECT :code, 'bcp', :description FROM (SELECT 1) x"
            " WHERE NOT EXISTS (SELECT 1 FROM permissions WHERE code = :code)"
        ),
        {"code": CODE, "description": DESCRIPTION},
    )
    for role in ROLES:
        conn.execute(
            sa.text(
                "INSERT INTO role_permissions (role_id, permission_id)"
                " SELECT r.id, p.id FROM roles r, permissions p"
                " WHERE r.code = :role AND p.code = :code"
                " AND NOT EXISTS (SELECT 1 FROM role_permissions rp"
                "  WHERE rp.role_id = r.id AND rp.permission_id = p.id)"
            ),
            {"role": role, "code": CODE},
        )
    _point_menu(conn, CODE)
    conn.execute(sa.text("UPDATE users SET permissions_version = permissions_version + 1"))


def downgrade():
    conn = op.get_bind()
    _point_menu(conn, OLD)
    for role in ROLES:
        conn.execute(
            sa.text(
                "DELETE FROM role_permissions"
                " WHERE role_id IN (SELECT id FROM roles WHERE code = :role)"
                " AND permission_id IN (SELECT id FROM permissions WHERE code = :code)"
            ),
            {"role": role, "code": CODE},
        )
    conn.execute(sa.text("UPDATE users SET permissions_version = permissions_version + 1"))
