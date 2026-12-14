"""BIA BCM Control Center (MoM 14 Dec), as SCCA's and RA's: the permission
`bianca.control_center.view` (Administrator and BCM Admin), the menu BIA > BCM Control Center,
and `bianca_job_runs`, which records each run of `flask bianca run-reminders` for the Control
Center's health panel.

The BCM board and the window exceptions are tabs of the Control Center, so the menu
BIA > Window exceptions is removed (its address now opens the Control Center's tab). The
permission `bianca.window.exception` itself stays: the tab still needs it.

Revision ID: b6d8f0a2c4e9
Revises: a9c1e3f5b7d2
Create Date: 2026-12-14 11:00:00
"""

import sqlalchemy as sa
from alembic import op

revision = "b6d8f0a2c4e9"
down_revision = "a9c1e3f5b7d2"
branch_labels = None
depends_on = None

PERMISSION = (
    "bianca.control_center.view",
    "bianca",
    "Open the BCM Control Center: one view of every BIA in flight, for BCM Admin",
)
ROLES = ("administrator", "bcm_admin")


def upgrade():
    conn = op.get_bind()
    if "bianca_job_runs" not in set(sa.inspect(conn).get_table_names()):
        op.create_table(
            "bianca_job_runs",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("job", sa.String(40), nullable=False),
            sa.Column("started_at", sa.DateTime(), nullable=False),
            sa.Column("finished_at", sa.DateTime()),
            sa.Column("result", sa.JSON()),
            sa.Column("skipped", sa.String(255)),
            sa.Column("error", sa.Text()),
        )
    indexes = {ix["name"] for ix in sa.inspect(conn).get_indexes("bianca_job_runs")}
    if "ix_bianca_job_runs_job" not in indexes:
        op.create_index("ix_bianca_job_runs_job", "bianca_job_runs", ["job"])
    if "ix_bianca_job_runs_started_at" not in indexes:
        op.create_index("ix_bianca_job_runs_started_at", "bianca_job_runs", ["started_at"])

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
            " SELECT 'bianca.control_center', 'BCM Control Center', 'i-lucide-layout-dashboard',"
            "  '/bianca/control-center', parent.id, 40, perm.id, 1"
            " FROM menus parent, permissions perm"
            " WHERE parent.code = 'bianca' AND perm.code = :code"
            " AND NOT EXISTS (SELECT 1 FROM menus WHERE code = 'bianca.control_center')"
        ),
        {"code": code},
    )
    conn.execute(sa.text("DELETE FROM menus WHERE code = 'bianca.window_exceptions'"))
    conn.execute(sa.text("UPDATE users SET permissions_version = permissions_version + 1"))


def downgrade():
    conn = op.get_bind()
    conn.execute(sa.text("DELETE FROM menus WHERE code = 'bianca.control_center'"))
    conn.execute(
        sa.text(
            "INSERT INTO menus"
            " (code, label, icon, route, parent_id, sort_order, permission_id, is_active)"
            " SELECT 'bianca.window_exceptions', 'Window exceptions', 'i-lucide-calendar-clock',"
            "  '/bianca/window-exceptions', parent.id, 40, perm.id, 1"
            " FROM menus parent, permissions perm"
            " WHERE parent.code = 'bianca' AND perm.code = 'bianca.window.exception'"
            " AND NOT EXISTS (SELECT 1 FROM menus WHERE code = 'bianca.window_exceptions')"
        )
    )
    # Every grant of the permission (an admin may have given it to another role too).
    conn.execute(
        sa.text(
            "DELETE FROM role_permissions"
            " WHERE permission_id IN (SELECT id FROM permissions WHERE code = :code)"
        ),
        {"code": PERMISSION[0]},
    )
    conn.execute(sa.text("DELETE FROM permissions WHERE code = :code"), {"code": PERMISSION[0]})
    conn.execute(sa.text("UPDATE users SET permissions_version = permissions_version + 1"))
    if "bianca_job_runs" in set(sa.inspect(conn).get_table_names()):
        op.drop_table("bianca_job_runs")
