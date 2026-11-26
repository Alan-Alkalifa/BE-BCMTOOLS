"""Master data > Master MTD
- Table bianca_mtd_master: the MTD choices of the BIA (Suggested MTD; Expected and dependency
  MTD), edited live in Master data. A BIA configuration version copies it when it is drafted,
  saved, submitted and published. The rows are filled from the active BIA configuration the
  first time the master is read (services/bianca/mtd_master.py), so nothing changes for users.
- Permissions masterdata.mtd.view (granted to every role holding bianca.config.view) and
  masterdata.mtd.manage (to every role holding bianca.config.manage). The menu is added by
  `flask rbac sync`, which runs after the migrations.

Revision ID: f1d7b3a9c5e2
Revises: a4c8e2f6b9d1
Create Date: 2026-11-23 11:00:00

MySQL commits DDL immediately, so every step checks what is already there.
"""

import sqlalchemy as sa
from alembic import op

revision = "f1d7b3a9c5e2"
down_revision = "a4c8e2f6b9d1"
branch_labels = None
depends_on = None

TABLE = "bianca_mtd_master"
# New permission -> the permission whose holders receive it.
GRANTS = {
    "masterdata.mtd.view": (
        "bianca.config.view",
        "Read Master data > Master MTD, the MTD choices of the BIA",
    ),
    "masterdata.mtd.manage": (
        "bianca.config.manage",
        "Add and change the MTD choices of the BIA in Master data > Master MTD (used from the"
        " next BIA configuration version)",
    ),
}


def upgrade():
    if not sa.inspect(op.get_bind()).has_table(TABLE):
        op.create_table(
            TABLE,
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("kind", sa.String(16), nullable=False),
            sa.Column("sort_order", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("code", sa.String(64)),
            sa.Column("value", sa.String(16), nullable=False),
            sa.Column("label", sa.String(255), nullable=False),
            sa.Column("description", sa.Text()),
            sa.Column("category", sa.String(32)),
            sa.Column("use_it", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("use_non_it", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
            sa.Column(
                "updated_by_id",
                sa.Integer(),
                sa.ForeignKey("users.id", ondelete="SET NULL"),
            ),
            sa.Column(
                "updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now()
            ),
            sa.UniqueConstraint("kind", "value", name="uq_bianca_mtd_master_value"),
        )

    conn = op.get_bind()
    for code, (holders_of, description) in GRANTS.items():
        find = sa.text("SELECT id FROM permissions WHERE code = :code")
        if conn.execute(find, {"code": code}).scalar() is None:
            conn.execute(
                sa.text(
                    "INSERT INTO permissions (code, module, description)"
                    " VALUES (:code, 'masterdata', :description)"
                ),
                {"code": code, "description": description},
            )
        conn.execute(
            sa.text(
                "INSERT INTO role_permissions (role_id, permission_id)"
                " SELECT DISTINCT rp.role_id, :permission_id FROM role_permissions rp"
                " JOIN permissions p ON p.id = rp.permission_id"
                " WHERE p.code = :holders_of AND rp.role_id NOT IN"
                " (SELECT role_id FROM (SELECT role_id FROM role_permissions"
                "  WHERE permission_id = :permission_id) AS granted)"
            ),
            {
                "permission_id": conn.execute(find, {"code": code}).scalar_one(),
                "holders_of": holders_of,
            },
        )
    conn.execute(sa.text("UPDATE users SET permissions_version = permissions_version + 1"))


def downgrade():
    conn = op.get_bind()
    conn.execute(sa.text("DELETE FROM menus WHERE code = 'masterdata.mtd'"))
    for code in GRANTS:
        conn.execute(
            sa.text(
                "DELETE FROM role_permissions WHERE permission_id IN"
                " (SELECT id FROM permissions WHERE code = :code)"
            ),
            {"code": code},
        )
        conn.execute(sa.text("DELETE FROM permissions WHERE code = :code"), {"code": code})
    op.drop_table(TABLE)
