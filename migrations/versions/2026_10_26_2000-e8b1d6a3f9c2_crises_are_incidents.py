"""Crises are called incidents: the Location menus, permission and role descriptions

Crises → Incidents and Crisis guidebook → Incident guidebook in the Location menu group; the
ra.manage and ra.crisis.declare descriptions and the BCM Admin / BCM Management role
descriptions say incident(s). Codes, routes (/crises) and API paths stay. A label or
description an admin changed is kept.

Revision ID: e8b1d6a3f9c2
Revises: c5e2b8d4f1a6
Create Date: 2026-10-26 20:00:00.000000
"""

import sqlalchemy as sa
from alembic import op

revision = "e8b1d6a3f9c2"
down_revision = "c5e2b8d4f1a6"
branch_labels = None
depends_on = None

# (table, column, code, old, new)
CHANGES = (
    ("menus", "label", "locations.crises", "Crises", "Incidents"),
    ("menus", "label", "locations.guidebook", "Crisis guidebook", "Incident guidebook"),
    (
        "permissions",
        "description",
        "ra.manage",
        "Delete any RA building or assessment, approve or return on behalf of a signer, edit the"
        " crisis guidebook",
        "Delete any RA building or assessment, approve or return on behalf of a signer, edit the"
        " incident guidebook",
    ),
    (
        "permissions",
        "description",
        "ra.crisis.declare",
        "Declare, update and close crisis events on the building map",
        "Declare, update and close incidents on the building map",
    ),
    (
        "roles",
        "description",
        "bcm_admin",
        "Works on every SCCA and RA: monitoring, the approval board, the settings, crises and"
        " the crisis guidebook.",
        "Works on every SCCA and RA: monitoring, the approval board, the settings, incidents and"
        " the incident guidebook.",
    ),
    (
        "roles",
        "description",
        "bcm_management",
        "Watches every SCCA in Monitoring and opens SCCAs and RAs read-only; declares and closes"
        " crises.",
        "Watches every SCCA in Monitoring and opens SCCAs and RAs read-only; declares and closes"
        " incidents.",
    ),
)


def _apply(forward: bool) -> None:
    conn = op.get_bind()
    tables = set(sa.inspect(conn).get_table_names())
    for table, column, code, old, new in CHANGES:
        if table not in tables:
            continue
        before, after = (old, new) if forward else (new, old)
        conn.execute(
            sa.text(
                f"UPDATE {table} SET {column} = :after"  # noqa: S608 (names from CHANGES)
                f" WHERE code = :code AND {column} = :before"
            ),
            {"code": code, "before": before, "after": after},
        )


def upgrade():
    _apply(forward=True)


def downgrade():
    _apply(forward=False)
