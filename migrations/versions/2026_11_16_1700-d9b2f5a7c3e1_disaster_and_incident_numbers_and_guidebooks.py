"""Disasters and incidents have their own reference numbers, and each has its own Guidebook

- Reference numbers: a disaster is DS-<year>-NNNN and an incident IC-<year>-NNNN, each type
  counting on its own. The crises numbered CR-<year>-NNNN are renumbered by their hazard's type
  (the setting in Administration > RA configuration > Disaster or incident, else a hazard in
  Natural disasters is a disaster), in their old order. The audit log keeps the numbers it
  recorded.
- Menus: Sites > Guidebook becomes Disaster > Guidebook (its label and whether it shows are
  kept). Incident > Guidebook is added by `flask rbac sync`, which runs after the migrations.

The downgrade numbers them CR-<year>-NNNN again (by year, then the order they were declared in)
and puts the Guidebook back under Sites.

Revision ID: d9b2f5a7c3e1
Revises: c4e8a1f6d2b9
Create Date: 2026-11-16 17:00:00.000000

MySQL commits DDL immediately, so every step checks what is already there.
"""

import sqlalchemy as sa
from alembic import op

revision = "d9b2f5a7c3e1"
down_revision = "c4e8a1f6d2b9"
branch_labels = None
depends_on = None

EVENTS = "ra_crisis_events"
PREFIX = {"disaster": "DS", "incident": "IC"}
OLD_PREFIX = "CR"
DISASTER_CATEGORY = "NAT"
OLD_MENU = ("locations.guidebook", "locations", "/disasters/guidebook")
NEW_MENU = ("disaster.guidebook", "disaster", "/disasters/guidebook")
ADDED_MENU = "incident.guidebook"


def _tables() -> set[str]:
    return set(sa.inspect(op.get_bind()).get_table_names())


def _types(conn) -> dict[str, str]:
    """Each known hazard's type, as services/ra/crisis.py: hazard_types works it out."""
    tables = _tables()
    if not {"ra_hazards", "ra_hazard_categories", "ra_formula_versions"} <= tables:
        return {}
    rows = conn.execute(
        sa.text(
            "SELECT h.code, c.code FROM ra_hazards h"
            " JOIN ra_hazard_categories c ON c.id = h.category_id"
            " JOIN ra_formula_versions v ON v.id = h.formula_version_id"
            " WHERE v.is_active = :yes"
        ),
        {"yes": True},
    ).all()
    stored = {}
    if "ra_hazard_types" in tables:
        stored = dict(conn.execute(sa.text("SELECT hazard_code, type FROM ra_hazard_types")).all())
    return {
        code: stored.get(code) or ("disaster" if category == DISASTER_CATEGORY else "incident")
        for code, category in rows
    }


def _renumber(conn, rows, prefix_of) -> None:
    """Number `rows` (id, ref_no, hazard_code) in order, `prefix_of(hazard_code)`-<year>-NNNN,
    after the highest number already used for that prefix and year."""
    taken: dict[str, int] = {}
    for _id, ref_no, hazard_code in rows:
        year = ref_no.split("-")[1]
        start = f"{prefix_of(hazard_code)}-{year}-"
        if start not in taken:
            latest = conn.execute(
                sa.text(
                    f"SELECT ref_no FROM {EVENTS} WHERE ref_no LIKE :p"  # noqa: S608
                    " ORDER BY ref_no DESC LIMIT 1"
                ),
                {"p": f"{start}%"},
            ).scalar()
            taken[start] = int(latest.rsplit("-", 1)[-1]) if latest else 0
        taken[start] += 1
        conn.execute(
            sa.text(f"UPDATE {EVENTS} SET ref_no = :r WHERE id = :i"),  # noqa: S608
            {"r": f"{start}{taken[start]:04d}", "i": _id},
        )


def _move_menu(conn, frm, to) -> None:
    if "menus" not in _tables():
        return
    code, _parent, _route = frm
    new_code, new_parent, new_route = to
    old_id = conn.execute(sa.text("SELECT id FROM menus WHERE code = :c"), {"c": code}).scalar()
    if old_id is None:
        return
    if conn.execute(sa.text("SELECT id FROM menus WHERE code = :c"), {"c": new_code}).scalar():
        conn.execute(sa.text("DELETE FROM menus WHERE id = :i"), {"i": old_id})
        return
    parent_id = conn.execute(
        sa.text("SELECT id FROM menus WHERE code = :c"), {"c": new_parent}
    ).scalar()
    if parent_id is None:
        return
    conn.execute(
        sa.text(
            "UPDATE menus SET code = :c, parent_id = :p, route = :r, sort_order = 40 WHERE id = :i"
        ),
        {"c": new_code, "p": parent_id, "r": new_route, "i": old_id},
    )


def upgrade():
    conn = op.get_bind()
    if EVENTS in _tables():
        types = _types(conn)
        rows = conn.execute(
            sa.text(
                f"SELECT id, ref_no, hazard_code FROM {EVENTS}"  # noqa: S608
                " WHERE ref_no LIKE :p ORDER BY ref_no"
            ),
            {"p": f"{OLD_PREFIX}-%"},
        ).all()
        _renumber(conn, rows, lambda code: PREFIX[types.get(code, "incident")])
    _move_menu(conn, OLD_MENU, NEW_MENU)


def downgrade():
    conn = op.get_bind()
    if "menus" in _tables():
        conn.execute(sa.text("DELETE FROM menus WHERE code = :c"), {"c": ADDED_MENU})
    _move_menu(conn, NEW_MENU, OLD_MENU)
    if EVENTS in _tables():
        rows = conn.execute(
            sa.text(
                f"SELECT id, ref_no, hazard_code FROM {EVENTS}"  # noqa: S608
                " WHERE ref_no LIKE :d OR ref_no LIKE :i"
            ),
            {"d": f"{PREFIX['disaster']}-%", "i": f"{PREFIX['incident']}-%"},
        ).all()
        rows = sorted(rows, key=lambda row: (row[1].split("-")[1], row[0]))
        _renumber(conn, rows, lambda _code: OLD_PREFIX)
