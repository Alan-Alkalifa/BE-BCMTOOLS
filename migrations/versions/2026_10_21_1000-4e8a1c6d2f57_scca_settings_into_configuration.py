"""SCCA settings become the Reminders tab of SCCA configuration

- The menu Administration > SCCA settings goes: the reminder, escalation and renewal rules are
  the Reminders tab of Administration > SCCA configuration, and the default and fixed signers
  are picked on its Sign-off steps tab. `/admin/settings/scca` still opens the tab.
- Every role that manages the SCCA settings also gets `scca.config.view`, so it keeps a way in.
- The V4.3 draft's note points to the Sign-off steps tab.

Revision ID: 4e8a1c6d2f57
Revises: 9d4b7e2a6c13
Create Date: 2026-10-21 10:00:00.000000

"""

import sqlalchemy as sa
from alembic import op

revision = "4e8a1c6d2f57"
down_revision = "9d4b7e2a6c13"
branch_labels = None
depends_on = None

OLD_NOTE = (
    "Prepared with the decided sign-off defaults. Set the default and fixed"
    " signers in Administration > SCCA settings, then publish."
)
NEW_NOTE = (
    "Prepared with the decided sign-off defaults. Pick the default and fixed signers on the"
    " Sign-off steps tab, then publish."
)


def _id(conn, table, code):
    assert table in {"permissions", "menus"}
    query = f"SELECT id FROM {table} WHERE code = :c"  # noqa: S608 (table from the set above)
    return conn.execute(sa.text(query), {"c": code}).scalar()


def upgrade():
    conn = op.get_bind()
    conn.execute(sa.text("DELETE FROM menus WHERE code = 'admin.scca_settings'"))
    settings, view = (
        _id(conn, "permissions", "scca.settings.manage"),
        _id(conn, "permissions", "scca.config.view"),
    )
    if settings and view:
        roles = conn.execute(
            sa.text(
                "SELECT role_id FROM role_permissions WHERE permission_id = :s AND role_id NOT IN"
                " (SELECT role_id FROM role_permissions WHERE permission_id = :v)"
            ),
            {"s": settings, "v": view},
        ).all()
        for (role_id,) in roles:
            conn.execute(
                sa.text("INSERT INTO role_permissions (role_id, permission_id) VALUES (:r, :p)"),
                {"r": role_id, "p": view},
            )
    conn.execute(
        sa.text("UPDATE scca_formula_versions SET notes = :n WHERE notes = :o"),
        {"n": NEW_NOTE, "o": OLD_NOTE},
    )
    conn.execute(sa.text("UPDATE users SET permissions_version = permissions_version + 1"))


def downgrade():
    conn = op.get_bind()
    if not _id(conn, "menus", "admin.scca_settings") and _id(conn, "menus", "admin"):
        conn.execute(
            sa.text(
                "INSERT INTO menus (code, label, icon, route, parent_id, sort_order,"
                " permission_id, is_active) VALUES ('admin.scca_settings', 'SCCA settings',"
                " 'i-lucide-sliders-horizontal', '/admin/settings/scca', :pa, 45, :pe, 1)"
            ),
            {
                "pa": _id(conn, "menus", "admin"),
                "pe": _id(conn, "permissions", "scca.settings.manage"),
            },
        )
    conn.execute(
        sa.text("UPDATE scca_formula_versions SET notes = :o WHERE notes = :n"),
        {"n": NEW_NOTE, "o": OLD_NOTE},
    )
    conn.execute(sa.text("UPDATE users SET permissions_version = permissions_version + 1"))
