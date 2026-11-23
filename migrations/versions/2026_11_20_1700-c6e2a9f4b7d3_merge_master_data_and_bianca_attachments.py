"""Merge Master data and BIANCA attachments and restore access on PRAMA databases.

Revision ID: c6e2a9f4b7d3
Revises: a6c9e2f4b7d1, f2b8d4a6c9e1
"""

import sqlalchemy as sa
from alembic import op

revision = "c6e2a9f4b7d3"
down_revision = ("a6c9e2f4b7d1", "f2b8d4a6c9e1")
branch_labels = None
depends_on = None


def upgrade() -> None:
    conn = op.get_bind()
    access_id = sa.text("SELECT id FROM permissions WHERE code = 'masterdata.access'")
    if conn.execute(access_id).scalar() is not None:
        return

    conn.execute(
        sa.text(
            "INSERT INTO permissions (code, module, description)"
            " VALUES ('masterdata.access', 'masterdata', 'See Administration > Master data')"
        )
    )
    conn.execute(
        sa.text(
            "INSERT INTO role_permissions (role_id, permission_id)"
            " SELECT DISTINCT rp.role_id, :permission_id FROM role_permissions rp"
            " JOIN permissions p ON p.id = rp.permission_id"
            " WHERE p.code IN ('sites.master', 'bianca.config.view')"
        ),
        {"permission_id": conn.execute(access_id).scalar_one()},
    )
    conn.execute(sa.text("UPDATE users SET permissions_version = permissions_version + 1"))


def downgrade() -> None:
    # Keep the permission for databases that already used the Master data branch.
    pass
