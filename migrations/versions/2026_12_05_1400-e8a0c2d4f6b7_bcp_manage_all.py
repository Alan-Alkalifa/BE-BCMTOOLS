"""BCP: the bcp.manage_all permission

- `bcp.manage_all`: create and change the draft BCP of any Group, not only the Groups the user
  coordinates in the final BIA. Decided 5 Dec 2026: BCM Admin manages BCPs beside the Group's
  BCM coordinator (replacing D39's "BCM Admin only reads"), and the Administrator keeps doing so
  through the permission instead of a check on its role code.
- Grants it to bcm_admin and administrator (the Administrator also gets it from
  `flask rbac sync`), as services/admin/rbac does for a new database.

Revision ID: e8a0c2d4f6b7
Revises: c4e6a8b0d2f1
Create Date: 2026-12-05 14:00:00

Safe to run again: each insert checks the row is not there yet.
"""

import sqlalchemy as sa
from alembic import op

revision = "e8a0c2d4f6b7"
down_revision = "c4e6a8b0d2f1"
branch_labels = None
depends_on = None

CODE = "bcp.manage_all"
DESCRIPTION = "Create and change the draft BCP of any Group, not only the Groups you coordinate"
ROLES = ("bcm_admin", "administrator")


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
    conn.execute(
        sa.text(
            "DELETE FROM role_permissions"
            " WHERE permission_id IN (SELECT id FROM permissions WHERE code = :code)"
        ),
        {"code": CODE},
    )
    conn.execute(sa.text("DELETE FROM permissions WHERE code = :code"), {"code": CODE})
    conn.execute(sa.text("UPDATE users SET permissions_version = permissions_version + 1"))
