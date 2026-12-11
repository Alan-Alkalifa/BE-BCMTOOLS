"""BIANCA assessment windows: campaign windows per BIA configuration version, BCM window
exceptions, window notices, and the BIA columns that record them. Adds permission
`bianca.window.exception` (Administrator and BCM Admin) and menus for Window exceptions and
BIA configuration > Assessment windows.

Revision ID: a1b2c3d4e5f6
Revises: e3a5c7e9b1d3
Create Date: 2026-12-09 11:00:00
"""

import sqlalchemy as sa
from alembic import op

revision = "a1b2c3d4e5f6"
down_revision = "e3a5c7e9b1d3"
branch_labels = None
depends_on = None

PERMISSION = (
    "bianca.window.exception",
    "bianca",
    "Open one Group for one reason outside the BIA assessment windows (window exceptions)",
)
ROLES = ("administrator", "bcm_admin")
COLUMNS = ("assessment_reason", "window_id", "exception_id", "edit_until")


def upgrade():
    conn = op.get_bind()
    tables = set(sa.inspect(conn).get_table_names())
    if "bianca_assessment_windows" not in tables:
        op.create_table(
            "bianca_assessment_windows",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column(
                "config_version_id",
                sa.Integer(),
                sa.ForeignKey("bianca_config_versions.id", ondelete="CASCADE"),
                nullable=False,
                index=True,
            ),
            sa.Column("key", sa.String(32), nullable=False, index=True),
            sa.Column("name", sa.String(120), nullable=False),
            sa.Column("reasons", sa.JSON(), nullable=False),
            sa.Column("starts_on", sa.Date(), nullable=False),
            sa.Column("ends_on", sa.Date(), nullable=False),
            sa.Column("grace_days", sa.SmallInteger(), nullable=False, server_default="0"),
            sa.Column("reminder_days", sa.JSON(), nullable=False),
            sa.Column("due_by", sa.Date()),
            sa.Column("repeat_yearly", sa.Boolean(), nullable=False, server_default="0"),
            sa.Column("sort_order", sa.Integer(), nullable=False, server_default="0"),
        )
    if "bianca_window_exceptions" not in tables:
        op.create_table(
            "bianca_window_exceptions",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("reason", sa.String(20), nullable=False),
            sa.Column("directorate", sa.String(255), nullable=False),
            sa.Column("sub_directorate", sa.String(255), nullable=False, server_default=""),
            sa.Column("org_group", sa.String(255), nullable=False, index=True),
            sa.Column("ends_on", sa.Date(), nullable=False),
            sa.Column("note", sa.Text(), nullable=False),
            sa.Column(
                "granted_by_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL")
            ),
            sa.Column("granted_at", sa.DateTime(), nullable=False),
            sa.Column(
                "updated_by_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL")
            ),
            sa.Column("updated_at", sa.DateTime()),
            sa.Column(
                "revoked_by_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL")
            ),
            sa.Column("revoked_at", sa.DateTime()),
        )
    if "bianca_window_notices" not in tables:
        op.create_table(
            "bianca_window_notices",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("window_key", sa.String(32), nullable=False, index=True),
            sa.Column("kind", sa.String(20), nullable=False),
            sa.Column("days_before", sa.SmallInteger(), nullable=False, server_default="0"),
            sa.Column(
                "user_id",
                sa.Integer(),
                sa.ForeignKey("users.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("sent_at", sa.DateTime(), nullable=False),
            sa.UniqueConstraint("window_key", "kind", "days_before", "user_id"),
        )

    cols = {col["name"] for col in sa.inspect(conn).get_columns("bianca_assessments")}
    if "assessment_reason" not in cols:
        op.add_column("bianca_assessments", sa.Column("assessment_reason", sa.String(20)))
    if "window_id" not in cols:
        op.add_column(
            "bianca_assessments",
            sa.Column(
                "window_id",
                sa.Integer(),
                sa.ForeignKey("bianca_assessment_windows.id", ondelete="SET NULL"),
            ),
        )
    if "exception_id" not in cols:
        op.add_column(
            "bianca_assessments",
            sa.Column(
                "exception_id",
                sa.Integer(),
                sa.ForeignKey("bianca_window_exceptions.id", ondelete="SET NULL"),
            ),
        )
    if "edit_until" not in cols:
        op.add_column("bianca_assessments", sa.Column("edit_until", sa.Date()))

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
            " SELECT 'bianca.window_exceptions', 'Window exceptions', 'i-lucide-calendar-clock',"
            "  '/bianca/window-exceptions', parent.id, 40, perm.id, 1"
            " FROM menus parent, permissions perm"
            " WHERE parent.code = 'bianca' AND perm.code = :code"
            " AND NOT EXISTS (SELECT 1 FROM menus WHERE code = 'bianca.window_exceptions')"
        ),
        {"code": code},
    )
    conn.execute(
        sa.text(
            "INSERT INTO menus"
            " (code, label, icon, route, parent_id, sort_order, permission_id, is_active)"
            " SELECT 'bianca_config.windows', 'Assessment windows', 'i-lucide-calendar-range',"
            "  '/admin/bianca-config?tab=windows', parent.id, 75, perm.id, 1"
            " FROM menus parent, permissions perm"
            " WHERE parent.code = 'admin.bianca-config' AND perm.code = 'bianca.config.view'"
            " AND NOT EXISTS (SELECT 1 FROM menus WHERE code = 'bianca_config.windows')"
        )
    )
    conn.execute(sa.text("UPDATE users SET permissions_version = permissions_version + 1"))


def downgrade():
    conn = op.get_bind()
    conn.execute(
        sa.text(
            "DELETE FROM menus WHERE code IN ('bianca.window_exceptions', 'bianca_config.windows')"
        )
    )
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
    for fk in sa.inspect(conn).get_foreign_keys("bianca_assessments"):
        if set(fk["constrained_columns"]) & {"window_id", "exception_id"} and fk.get("name"):
            op.drop_constraint(fk["name"], "bianca_assessments", type_="foreignkey")
    cols = {col["name"] for col in sa.inspect(conn).get_columns("bianca_assessments")}
    for column in COLUMNS:
        if column in cols:
            op.drop_column("bianca_assessments", column)
    tables = set(sa.inspect(conn).get_table_names())
    for table in (
        "bianca_window_notices",
        "bianca_window_exceptions",
        "bianca_assessment_windows",
    ):
        if table in tables:
            op.drop_table(table)
