"""RA Task Management and approval reminders

- Buildings (ra_locations) and incidents (ra_crisis_events) count the reminders their
  approvers got while they wait for approval: approval_reminders_sent, approval_reminded_at,
  approval_escalated_at.
- RA settings: incident_reminder_hours (1) and incident_escalate_hours (4), for incidents
  waiting for approval (buildings follow the sign-off reminder rules).
- A top-level menu "Task Management" (/tasks, after Location) for `ra.location.approve`.

Idempotent: MySQL commits DDL at once, so a re-run skips what already exists.

Revision ID: d1a7c3e9f5b2
Revises: c7e1f9a3b5d2
Create Date: 2026-10-30 09:00:00.000000
"""

import sqlalchemy as sa
from alembic import op

revision = "d1a7c3e9f5b2"
down_revision = "c7e1f9a3b5d2"
branch_labels = None
depends_on = None

COUNTERS = (
    ("approval_reminders_sent", lambda: sa.Integer(), "0", False),
    ("approval_reminded_at", lambda: sa.DateTime(), None, True),
    ("approval_escalated_at", lambda: sa.DateTime(), None, True),
)
TABLES = ("ra_locations", "ra_crisis_events")
SETTINGS = (("incident_reminder_hours", "1"), ("incident_escalate_hours", "4"))
MENU = ("tasks", "Task Management", "i-lucide-list-todo", "/tasks", 60, "ra.location.approve")


def _columns(conn, table: str) -> set[str]:
    return {column["name"] for column in sa.inspect(conn).get_columns(table)}


def _menu(conn):
    return conn.execute(sa.text("SELECT id FROM menus WHERE code = :c"), {"c": MENU[0]}).scalar()


def upgrade():
    conn = op.get_bind()
    tables = set(sa.inspect(conn).get_table_names())
    for table in TABLES:
        if table not in tables:
            continue
        have = _columns(conn, table)
        for name, kind, default, nullable in COUNTERS:
            if name not in have:
                op.add_column(
                    table, sa.Column(name, kind(), nullable=nullable, server_default=default)
                )
    if "ra_settings" in tables:
        have = _columns(conn, "ra_settings")
        for name, default in SETTINGS:
            if name not in have:
                op.add_column(
                    "ra_settings",
                    sa.Column(name, sa.Integer(), nullable=False, server_default=default),
                )
    if "menus" in tables and not _menu(conn):
        code, label, icon, route, order, permission = MENU
        permission_id = conn.execute(
            sa.text("SELECT id FROM permissions WHERE code = :p"), {"p": permission}
        ).scalar()
        conn.execute(
            sa.text(
                "INSERT INTO menus (code, label, icon, route, parent_id, sort_order,"
                " permission_id, is_active) VALUES (:c, :l, :i, :r, NULL, :o, :pe, 1)"
            ),
            {"c": code, "l": label, "i": icon, "r": route, "o": order, "pe": permission_id},
        )


def downgrade():
    conn = op.get_bind()
    tables = set(sa.inspect(conn).get_table_names())
    if "menus" in tables:
        conn.execute(sa.text("DELETE FROM menus WHERE code = :c"), {"c": MENU[0]})
    if "ra_settings" in tables:
        have = _columns(conn, "ra_settings")
        with op.batch_alter_table("ra_settings") as batch:
            for name, _default in SETTINGS:
                if name in have:
                    batch.drop_column(name)
    for table in TABLES:
        if table not in tables:
            continue
        have = _columns(conn, table)
        with op.batch_alter_table(table) as batch:
            for name, *_ in COUNTERS:
                if name in have:
                    batch.drop_column(name)
