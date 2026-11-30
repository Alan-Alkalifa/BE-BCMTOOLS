"""BCM Admin keeps the organization structure
- The bcm_admin role gets masterdata.organization.manage: with the administrators, the BCM team
  records organization changes and confirms or dismisses the changes an HR import found
  (Master data > Organization structure).

Revision ID: d4f6b8c0e1a3
Revises: c3e5a7b9d2f4
Create Date: 2026-11-24 10:00:00
"""

import sqlalchemy as sa
from alembic import op

revision = "d4f6b8c0e1a3"
down_revision = "c3e5a7b9d2f4"
branch_labels = None
depends_on = None

GRANT = (
    "INSERT INTO role_permissions (role_id, permission_id)"
    " SELECT r.id, p.id FROM roles r, permissions p"
    " WHERE r.code = 'bcm_admin' AND p.code = 'masterdata.organization.manage'"
    " AND NOT EXISTS (SELECT 1 FROM role_permissions rp"
    "  WHERE rp.role_id = r.id AND rp.permission_id = p.id)"
)
REVOKE = (
    "DELETE rp FROM role_permissions rp"
    " JOIN roles r ON r.id = rp.role_id JOIN permissions p ON p.id = rp.permission_id"
    " WHERE r.code = 'bcm_admin' AND p.code = 'masterdata.organization.manage'"
)


def upgrade():
    conn = op.get_bind()
    conn.execute(sa.text(GRANT))
    conn.execute(sa.text("UPDATE users SET permissions_version = permissions_version + 1"))


def downgrade():
    conn = op.get_bind()
    conn.execute(sa.text(REVOKE))
    conn.execute(sa.text("UPDATE users SET permissions_version = permissions_version + 1"))
