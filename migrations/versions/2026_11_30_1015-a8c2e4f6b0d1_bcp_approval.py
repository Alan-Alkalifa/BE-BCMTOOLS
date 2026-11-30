"""BCP > Approval workflow: on-behalf metadata, permission, and sidebar menu.

Revision ID: a8c2e4f6b0d1
Revises: c8e0a2b4d6f8
Create Date: 2026-11-30 10:15:00
"""

import sqlalchemy as sa
from alembic import op

revision = "a8c2e4f6b0d1"
down_revision = "c8e0a2b4d6f8"
branch_labels = None
depends_on = None

PERMISSION = (
    "bcp.approval.manage",
    "bcp",
    "Manage BCP approval on the board (reassign steps and approve on behalf)",
)
ROLES = ("administrator", "bcm_admin", "bcm_management")


def upgrade():
    conn = op.get_bind()
    cols = {col["name"] for col in sa.inspect(conn).get_columns("bcp_signoffs")}
    if "on_behalf_by_id" not in cols:
        op.add_column(
            "bcp_signoffs",
            sa.Column("on_behalf_by_id", sa.Integer(), sa.ForeignKey("users.id")),
        )
    if "evidence_attachment_id" not in cols:
        op.add_column(
            "bcp_signoffs",
            sa.Column(
                "evidence_attachment_id",
                sa.Integer(),
                sa.ForeignKey("bcp_attachments.id", ondelete="SET NULL"),
            ),
        )

    code, module, description = PERMISSION
    conn.execute(
        sa.text(
            "INSERT INTO permissions (code, module, description)"
            " SELECT :code, :module, :description FROM (SELECT 1) x"
            " WHERE NOT EXISTS (SELECT 1 FROM permissions WHERE code = :code)"
        ),
        {"code": code, "module": module, "description": description},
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
            {"role": role, "code": code},
        )
    conn.execute(
        sa.text(
            "INSERT INTO menus"
            " (code, label, icon, route, parent_id, sort_order, permission_id, is_active)"
            " SELECT 'bcp.approval', 'Approval', 'i-lucide-badge-check', '/bcp/approval',"
            "  parent.id, 30, perm.id, 1"
            " FROM menus parent, permissions perm"
            " WHERE parent.code = 'bcp' AND perm.code = 'bcp.access'"
            " AND NOT EXISTS (SELECT 1 FROM menus WHERE code = 'bcp.approval')"
        )
    )
    conn.execute(sa.text("UPDATE users SET permissions_version = permissions_version + 1"))


def downgrade():
    conn = op.get_bind()
    conn.execute(sa.text("DELETE FROM menus WHERE code = 'bcp.approval'"))
    for role in ROLES:
        conn.execute(
            sa.text(
                "DELETE FROM role_permissions"
                " WHERE role_id IN (SELECT id FROM roles WHERE code = :role)"
                " AND permission_id IN (SELECT id FROM permissions WHERE code = :code)"
            ),
            {"role": role, "code": PERMISSION[0]},
        )
    conn.execute(sa.text("DELETE FROM permissions WHERE code = :code"), {"code": PERMISSION[0]})
    conn.execute(sa.text("UPDATE users SET permissions_version = permissions_version + 1"))
    for fk in sa.inspect(conn).get_foreign_keys("bcp_signoffs"):
        if set(fk["constrained_columns"]) & {"evidence_attachment_id", "on_behalf_by_id"}:
            if fk.get("name"):
                op.drop_constraint(fk["name"], "bcp_signoffs", type_="foreignkey")
    cols = {col["name"] for col in sa.inspect(conn).get_columns("bcp_signoffs")}
    if "evidence_attachment_id" in cols:
        op.drop_column("bcp_signoffs", "evidence_attachment_id")
    if "on_behalf_by_id" in cols:
        op.drop_column("bcp_signoffs", "on_behalf_by_id")
