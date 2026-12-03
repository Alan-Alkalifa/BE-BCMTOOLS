"""SCCA assessment windows: campaign windows per configuration version, BCM window
exceptions, window notices, and the SCCA columns that record them (plus the planned go-live
date of a New application). The permission `scca.window.exception` (Administrator and BCM
Admin) and the SCCA > Window exceptions menu.

Nothing changes for users until a published configuration version marks a reason
"Windows only": a reason without the `availability` rule stays open all year.

Revision ID: d2e4f6a8b0c3
Revises: d2f4a6c8e0b1
Create Date: 2026-12-03 09:00:00
"""

import sqlalchemy as sa
from alembic import op

revision = "d2e4f6a8b0c3"
down_revision = "d2f4a6c8e0b1"
branch_labels = None
depends_on = None

PERMISSION = (
    "scca.window.exception",
    "scca",
    "Open one application for one reason outside the assessment windows (window exceptions)",
)
ROLES = ("administrator", "bcm_admin")
COLUMNS = ("window_id", "exception_id", "edit_until", "planned_go_live")


def upgrade():
    conn = op.get_bind()
    tables = set(sa.inspect(conn).get_table_names())
    if "scca_assessment_windows" not in tables:
        op.create_table(
            "scca_assessment_windows",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column(
                "formula_version_id",
                sa.Integer(),
                sa.ForeignKey("scca_formula_versions.id", ondelete="CASCADE"),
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
            sa.Column("sort_order", sa.Integer(), nullable=False, server_default="0"),
        )
    if "scca_window_exceptions" not in tables:
        op.create_table(
            "scca_window_exceptions",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("reason", sa.String(20), nullable=False),
            sa.Column(
                "application_id",
                sa.Integer(),
                sa.ForeignKey("applications.id", ondelete="SET NULL"),
                index=True,
            ),
            sa.Column("application_code", sa.String(64), index=True),
            sa.Column("application_name", sa.String(255)),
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
    if "scca_window_notices" not in tables:
        op.create_table(
            "scca_window_notices",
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

    cols = {col["name"] for col in sa.inspect(conn).get_columns("scca_assessments")}
    if "window_id" not in cols:
        op.add_column(
            "scca_assessments",
            sa.Column(
                "window_id",
                sa.Integer(),
                sa.ForeignKey("scca_assessment_windows.id", ondelete="SET NULL"),
            ),
        )
    if "exception_id" not in cols:
        op.add_column(
            "scca_assessments",
            sa.Column(
                "exception_id",
                sa.Integer(),
                sa.ForeignKey("scca_window_exceptions.id", ondelete="SET NULL"),
            ),
        )
    if "edit_until" not in cols:
        op.add_column("scca_assessments", sa.Column("edit_until", sa.Date()))
    if "planned_go_live" not in cols:
        op.add_column("scca_assessments", sa.Column("planned_go_live", sa.Date()))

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
            " SELECT 'scca.window_exceptions', 'Window exceptions', 'i-lucide-calendar-clock',"
            "  '/scca/window-exceptions', parent.id, 40, perm.id, 1"
            " FROM menus parent, permissions perm"
            " WHERE parent.code = 'scca' AND perm.code = :code"
            " AND NOT EXISTS (SELECT 1 FROM menus WHERE code = 'scca.window_exceptions')"
        ),
        {"code": code},
    )
    conn.execute(sa.text("UPDATE users SET permissions_version = permissions_version + 1"))


def downgrade():
    conn = op.get_bind()
    conn.execute(sa.text("DELETE FROM menus WHERE code = 'scca.window_exceptions'"))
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
    for fk in sa.inspect(conn).get_foreign_keys("scca_assessments"):
        if set(fk["constrained_columns"]) & {"window_id", "exception_id"} and fk.get("name"):
            op.drop_constraint(fk["name"], "scca_assessments", type_="foreignkey")
    cols = {col["name"] for col in sa.inspect(conn).get_columns("scca_assessments")}
    for column in COLUMNS:
        if column in cols:
            op.drop_column("scca_assessments", column)
    tables = set(sa.inspect(conn).get_table_names())
    for table in ("scca_window_notices", "scca_window_exceptions", "scca_assessment_windows"):
        if table in tables:
            op.drop_table(table)
