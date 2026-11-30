"""BCP > Monitoring: the bcp.monitor permission

- `bcp.monitor`: see BCP Monitoring (KPIs, the list, renewals, approval waits and exports) and
  open every BCP read-only from it. The permission and the BCP > Monitoring menu are added by
  `flask rbac sync`; this grants it to the system roles of an existing database, as
  services/admin/rbac.BCP_GRANTS does for a new one.

Revision ID: a4c6e8b0d2f4
Revises: e1a3c5b7d9f2
Create Date: 2026-11-30 10:00:00
"""

import sqlalchemy as sa
from alembic import op

revision = "a4c6e8b0d2f4"
down_revision = "e1a3c5b7d9f2"
branch_labels = None
depends_on = None

CODE = "bcp.monitor"
DESCRIPTION = "See BCP Monitoring: KPIs, the list of BCPs, renewals, approval waits and exports"
ROLES = ("bcm_admin", "bcm_management")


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
    conn.execute(sa.text("UPDATE users SET permissions_version = permissions_version + 1"))


def downgrade():
    conn = op.get_bind()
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
