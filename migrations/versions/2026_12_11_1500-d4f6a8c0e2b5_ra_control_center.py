"""RA and RA Branch BCM Control Center, as SCCA's (b1d3f5a7c9e2): the permissions
`ra.control_center.view` and `ra_branch.control_center.view` (Administrator and BCM Admin), the
menus RA HO > BCM Control Center and RA Branch > BCM Control Center, and `ra_job_runs`, which
records each run of `flask ra run-reminders` for the Control Centers' health panel.

The BCM board and the window exceptions are tabs of the Control Center, so the menus
RA HO > Window exceptions and RA Branch > Window exceptions are removed (their addresses now open
the Control Center's tab). The permissions `ra.window.exception` and
`ra_branch.window.exception` stay: the tab still needs them.

Revision ID: d4f6a8c0e2b5
Revises: c8e2f4a6b0d3
Create Date: 2026-12-11 15:00:00
"""

import sqlalchemy as sa
from alembic import op

revision = "d4f6a8c0e2b5"
down_revision = "c8e2f4a6b0d3"
branch_labels = None
depends_on = None

# (permission, description, menu code, parent menu, route, retired menu, its route, its permission)
MODULES = (
    (
        "ra.control_center.view",
        "Open the RA BCM Control Center: one view of every RA in flight, for BCM Admin",
        "ra.control_center",
        "ra",
        "/ra/control-center",
        "ra.window_exceptions",
        "/ra/window-exceptions",
        "ra.window.exception",
    ),
    (
        "ra_branch.control_center.view",
        "Open the RA Branch BCM Control Center: one view of every RA Branch in flight, for BCM "
        "Admin",
        "ra_branch.control_center",
        "ra_branch",
        "/ra-branch/control-center",
        "ra_branch.window_exceptions",
        "/ra-branch/window-exceptions",
        "ra_branch.window.exception",
    ),
)
ROLES = ("administrator", "bcm_admin")


def upgrade():
    conn = op.get_bind()
    if "ra_job_runs" not in set(sa.inspect(conn).get_table_names()):
        op.create_table(
            "ra_job_runs",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("job", sa.String(40), nullable=False),
            sa.Column("started_at", sa.DateTime(), nullable=False),
            sa.Column("finished_at", sa.DateTime()),
            sa.Column("result", sa.JSON()),
            sa.Column("skipped", sa.String(255)),
            sa.Column("error", sa.Text()),
        )
    indexes = {ix["name"] for ix in sa.inspect(conn).get_indexes("ra_job_runs")}
    if "ix_ra_job_runs_job" not in indexes:
        op.create_index("ix_ra_job_runs_job", "ra_job_runs", ["job"])
    if "ix_ra_job_runs_started_at" not in indexes:
        op.create_index("ix_ra_job_runs_started_at", "ra_job_runs", ["started_at"])

    for code, description, menu, parent, route, retired, _old, _old_perm in MODULES:
        conn.execute(
            sa.text(
                "INSERT INTO permissions (code, module, description)"
                " SELECT :code, 'ra', :description FROM (SELECT 1) x"
                " WHERE NOT EXISTS (SELECT 1 FROM permissions WHERE code = :code)"
            ),
            {"code": code, "description": description},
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
                " SELECT :menu, 'BCM Control Center', 'i-lucide-layout-dashboard',"
                "  :route, parent.id, 40, perm.id, 1"
                " FROM menus parent, permissions perm"
                " WHERE parent.code = :parent AND perm.code = :code"
                " AND NOT EXISTS (SELECT 1 FROM menus WHERE code = :menu)"
            ),
            {"menu": menu, "route": route, "parent": parent, "code": code},
        )
        conn.execute(sa.text("DELETE FROM menus WHERE code = :retired"), {"retired": retired})
    conn.execute(sa.text("UPDATE users SET permissions_version = permissions_version + 1"))


def downgrade():
    conn = op.get_bind()
    for code, _description, menu, parent, _route, retired, old_route, old_perm in MODULES:
        conn.execute(sa.text("DELETE FROM menus WHERE code = :menu"), {"menu": menu})
        conn.execute(
            sa.text(
                "INSERT INTO menus"
                " (code, label, icon, route, parent_id, sort_order, permission_id, is_active)"
                " SELECT :retired, 'Window exceptions', 'i-lucide-calendar-clock',"
                "  :route, parent.id, 40, perm.id, 1"
                " FROM menus parent, permissions perm"
                " WHERE parent.code = :parent AND perm.code = :perm"
                " AND NOT EXISTS (SELECT 1 FROM menus WHERE code = :retired)"
            ),
            {"retired": retired, "route": old_route, "parent": parent, "perm": old_perm},
        )
        # Every grant of the permission (an admin may have given it to another role too).
        conn.execute(
            sa.text(
                "DELETE FROM role_permissions"
                " WHERE permission_id IN (SELECT id FROM permissions WHERE code = :code)"
            ),
            {"code": code},
        )
        conn.execute(sa.text("DELETE FROM permissions WHERE code = :code"), {"code": code})
    conn.execute(sa.text("UPDATE users SET permissions_version = permissions_version + 1"))
    if "ra_job_runs" in set(sa.inspect(conn).get_table_names()):
        op.drop_table("ra_job_runs")
