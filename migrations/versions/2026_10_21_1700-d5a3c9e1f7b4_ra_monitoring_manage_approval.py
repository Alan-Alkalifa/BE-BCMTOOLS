"""RA and RA Branch in three menus: Monitoring, Manage and Approval (as SCCA)

- "Assessments" becomes "Manage" (/ra/manage, /ra-branch/manage); a label an admin changed is
  kept. "Monitoring" and "Approval" are added before and after it.
- The other RA menus move down to make room, unless an admin changed their order.

Revision ID: d5a3c9e1f7b4
Revises: c8d1f4a6b2e9
Create Date: 2026-10-21 17:00:00.000000
"""

import sqlalchemy as sa
from alembic import op

revision = "d5a3c9e1f7b4"
down_revision = "c8d1f4a6b2e9"
branch_labels = None
depends_on = None

# group, base route
GROUPS = (("ra", "/ra"), ("ra_branch", "/ra-branch"))
# code suffix: (old order, new order)
ORDERS = {
    "ra": {"locations": (20, 40), "map": (30, 50), "crises": (40, 60), "playbook": (50, 70)},
    "ra_branch": {"locations": (20, 40)},
}


def _id(conn, code):
    return conn.execute(sa.text("SELECT id FROM menus WHERE code = :c"), {"c": code}).scalar()


def _add(conn, code, label, icon, route, parent, order):
    if _id(conn, code) or not _id(conn, parent):
        return
    permission = conn.execute(
        sa.text("SELECT id FROM permissions WHERE code = 'ra.access'")
    ).scalar()
    conn.execute(
        sa.text(
            "INSERT INTO menus (code, label, icon, route, parent_id, sort_order, permission_id,"
            " is_active) VALUES (:c, :l, :i, :r, :pa, :o, :pe, 1)"
        ),
        {"c": code, "l": label, "i": icon, "r": route, "pa": _id(conn, parent), "o": order,
         "pe": permission},
    )  # fmt: skip


def upgrade():
    conn = op.get_bind()
    for group, base in GROUPS:
        for suffix, (old, new) in ORDERS[group].items():
            conn.execute(
                sa.text("UPDATE menus SET sort_order = :n WHERE code = :c AND sort_order = :o"),
                {"n": new, "c": f"{group}.{suffix}", "o": old},
            )
        if _id(conn, f"{group}.assessments") and not _id(conn, f"{group}.manage"):
            conn.execute(
                sa.text(
                    "UPDATE menus SET code = :new, route = :r, icon = 'i-lucide-list-checks',"
                    " sort_order = 20, label = CASE WHEN label = 'Assessments' THEN 'Manage'"
                    " ELSE label END WHERE code = :old"
                ),
                {"new": f"{group}.manage", "r": f"{base}/manage", "old": f"{group}.assessments"},
            )
        _add(conn, f"{group}.monitoring", "Monitoring", "i-lucide-chart-column",
             f"{base}/monitoring", group, 10)  # fmt: skip
        _add(conn, f"{group}.manage", "Manage", "i-lucide-list-checks", f"{base}/manage", group, 20)
        _add(conn, f"{group}.approval", "Approval", "i-lucide-badge-check",
             f"{base}/approval", group, 30)  # fmt: skip


def downgrade():
    conn = op.get_bind()
    for group, base in GROUPS:
        conn.execute(
            sa.text("DELETE FROM menus WHERE code IN (:m, :a)"),
            {"m": f"{group}.monitoring", "a": f"{group}.approval"},
        )
        conn.execute(
            sa.text(
                "UPDATE menus SET code = :old, route = :r, icon = 'i-lucide-clipboard-list',"
                " sort_order = 10, label = CASE WHEN label = 'Manage' THEN 'Assessments'"
                " ELSE label END WHERE code = :new"
            ),
            {"old": f"{group}.assessments", "r": base, "new": f"{group}.manage"},
        )
        for suffix, (old, new) in ORDERS[group].items():
            conn.execute(
                sa.text("UPDATE menus SET sort_order = :o WHERE code = :c AND sort_order = :n"),
                {"o": old, "c": f"{group}.{suffix}", "n": new},
            )
