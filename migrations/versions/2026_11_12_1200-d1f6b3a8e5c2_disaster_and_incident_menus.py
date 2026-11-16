"""Disaster and Incident menus, and whether each hazard is a disaster or an incident

- ra_hazard_types: the type of a hazard (disaster or incident), a live setting edited in
  Administration > RA configuration > Disaster or incident. Without a row a hazard in Natural
  disasters (H01-H09) is a disaster and any other an incident, so nothing is seeded.
- The menu Location > Disasters goes: the groups Disaster and Incident (Monitoring, Manage,
  Approval each) are added by `flask rbac sync`, which runs after the migrations (and, after a
  downgrade, adds Location > Disasters back). Location > Disaster guidebook is called Guidebook.
- The descriptions of location.access, ra.crisis.declare and ra.location.approve name
  incidents too. A label or description an admin changed is kept.

Revision ID: d1f6b3a8e5c2
Revises: c9e4a7f2b5d1
Create Date: 2026-11-12 12:00:00.000000

MySQL commits DDL immediately, so every step checks what is already there.
"""

import sqlalchemy as sa
from alembic import op

revision = "d1f6b3a8e5c2"
down_revision = "c9e4a7f2b5d1"
branch_labels = None
depends_on = None

TABLE = "ra_hazard_types"
OLD_MENU = "locations.crises"
# Children first: deleting a group cascades in MySQL, not always elsewhere.
NEW_MENUS = (
    "disaster.monitoring",
    "disaster.manage",
    "disaster.approval",
    "disaster",
    "incident.monitoring",
    "incident.manage",
    "incident.approval",
    "incident",
)

# (table, column, code, old, new)
WORDING = (
    ("menus", "label", "locations.guidebook", "Disaster guidebook", "Guidebook"),
    (
        "permissions",
        "description",
        "location.access",
        "See the Location menu: every building and branch, the building map, disasters and the"
        " disaster guidebook (read only; adding and editing need RA edit rights)",
        "See the Location, Disaster and Incident menus: every building and branch, the building"
        " map, disasters, incidents and the guidebook (read only; adding and editing need RA"
        " edit rights)",
    ),
    (
        "permissions",
        "description",
        "ra.crisis.declare",
        "Declare, update and close disasters on the building map",
        "Declare, update and close disasters and incidents on the building map",
    ),
    (
        "permissions",
        "description",
        "ra.location.approve",
        "Approve or reject new buildings, building deactivations and declared disasters"
        " requested by someone else",
        "Approve or reject new buildings, building deactivations and declared disasters and"
        " incidents requested by someone else",
    ),
)


def _tables() -> set[str]:
    return set(sa.inspect(op.get_bind()).get_table_names())


def _wording(forward: bool) -> None:
    conn = op.get_bind()
    tables = _tables()
    for table, column, code, old, new in WORDING:
        if table not in tables:
            continue
        before, after = (old, new) if forward else (new, old)
        conn.execute(
            sa.text(
                f"UPDATE {table} SET {column} = :after"  # noqa: S608 (names from WORDING)
                f" WHERE code = :code AND {column} = :before"
            ),
            {"code": code, "before": before, "after": after},
        )


def _menus(forward: bool) -> None:
    if "menus" not in _tables():
        return
    conn = op.get_bind()
    if forward:
        conn.execute(sa.text("DELETE FROM menus WHERE code = :c"), {"c": OLD_MENU})
        return
    for code in NEW_MENUS:
        conn.execute(sa.text("DELETE FROM menus WHERE code = :c"), {"c": code})


def upgrade():
    if TABLE not in _tables():
        op.create_table(
            TABLE,
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("hazard_code", sa.String(8), nullable=False, unique=True),
            sa.Column("type", sa.String(8), nullable=False),
            sa.Column(
                "updated_by_id",
                sa.Integer(),
                sa.ForeignKey(
                    "users.id", name="fk_ra_hazard_types_updated_by_id_users", ondelete="SET NULL"
                ),
                nullable=True,
            ),
            sa.Column("updated_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
        )
    _menus(forward=True)
    _wording(forward=True)


def downgrade():
    _wording(forward=False)
    _menus(forward=False)
    if TABLE in _tables():
        op.drop_table(TABLE)
