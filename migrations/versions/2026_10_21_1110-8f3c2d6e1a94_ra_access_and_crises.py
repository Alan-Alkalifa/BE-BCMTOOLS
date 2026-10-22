"""RA permissions and menus, crisis events and the crisis playbook

Revision ID: 8f3c2d6e1a94
Revises: 5a1e9c3b7d20
Create Date: 2026-10-21 11:10:00.000000

- Permissions ra.access, ra.edit, ra.manage, ra.crisis.declare, granted to the default roles
  as in services/admin/rbac.py (RA_GRANTS), and the RA and RA Branch menus. `flask rbac sync`
  adds the same to a fresh database; this does it for one that already has roles.
- New tables: ra_crisis_events, ra_crisis_updates (the history), ra_playbooks and
  ra_playbook_steps, with the starter steps from migrations/data/ra_crisis_playbook_starter.json
  (marked not reviewed).

Idempotent: MySQL commits DDL immediately, so a re-run skips what exists.
"""

import json
from pathlib import Path

import sqlalchemy as sa
from alembic import op

revision = "8f3c2d6e1a94"
down_revision = "5a1e9c3b7d20"
branch_labels = None
depends_on = None

STARTER = json.loads(
    (Path(__file__).resolve().parents[1] / "data" / "ra_crisis_playbook_starter.json").read_text(
        "utf-8"
    )
)
PHASES = ("immediate", "stabilise", "recover")
PERMISSIONS = [
    (
        "ra.access",
        "See the RA menus and the location map; open assessments and locations; sign off when"
        " assigned",
    ),
    ("ra.edit", "Create and edit RA locations and assessments; delete what you created"),
    (
        "ra.manage",
        "Delete any RA location or assessment, approve or return on behalf of a signer, edit the"
        " crisis playbook",
    ),
    ("ra.crisis.declare", "Declare, update and close crisis events on the location map"),
]
GRANTS = {
    "administrator": ("ra.access", "ra.edit", "ra.manage", "ra.crisis.declare"),
    "bcm_admin": ("ra.access", "ra.edit", "ra.manage", "ra.crisis.declare"),
    "bcm_management": ("ra.access", "ra.crisis.declare"),
    "bcm_user": ("ra.access", "ra.edit"),
    "viewer": ("ra.access",),
}
# code, label, icon, route, parent code, order, permission
MENUS = (
    ("ra", "RA", "i-lucide-building-2", None, None, 30, None),
    ("ra.assessments", "Assessments", "i-lucide-clipboard-list", "/ra", "ra", 10, "ra.access"),
    ("ra.locations", "Locations", "i-lucide-building", "/ra/locations", "ra", 20, "ra.access"),
    ("ra.map", "Location map", "i-lucide-map", "/ra/map", "ra", 30, "ra.access"),
    ("ra.crises", "Crises", "i-lucide-siren", "/ra/crises", "ra", 40, "ra.access"),
    (
        "ra.playbook",
        "Crisis playbook",
        "i-lucide-book-marked",
        "/ra/playbook",
        "ra",
        50,
        "ra.access",
    ),
    ("ra_branch", "RA Branch", "i-lucide-landmark", None, None, 40, None),
    (
        "ra_branch.assessments",
        "Assessments",
        "i-lucide-clipboard-list",
        "/ra-branch",
        "ra_branch",
        10,
        "ra.access",
    ),
    (
        "ra_branch.locations",
        "Branches",
        "i-lucide-landmark",
        "/ra-branch/locations",
        "ra_branch",
        20,
        "ra.access",
    ),
)


def _id(conn, table, code):
    assert table in {"permissions", "roles", "menus"}
    query = f"SELECT id FROM {table} WHERE code = :c"  # noqa: S608 (table from the set above)
    return conn.execute(sa.text(query), {"c": code}).scalar()


def _tables() -> set[str]:
    return set(sa.inspect(op.get_bind()).get_table_names())


def _schema():
    existing = _tables()
    if "ra_playbooks" not in existing:
        op.create_table(
            "ra_playbooks",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("hazard_code", sa.String(8), nullable=False, unique=True),
            sa.Column("reviewed", sa.Boolean(), nullable=False, server_default="0"),
            sa.Column("updated_by_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
            sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        )
    if "ra_playbook_steps" not in existing:
        op.create_table(
            "ra_playbook_steps",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column(
                "playbook_id",
                sa.Integer(),
                sa.ForeignKey("ra_playbooks.id", ondelete="CASCADE"),
                nullable=False,
                index=True,
            ),
            sa.Column("phase", sa.String(16), nullable=False),
            sa.Column("phase_order", sa.Integer(), nullable=False),
            sa.Column("seq", sa.Integer(), nullable=False),
            sa.Column("text", sa.Text(), nullable=False),
        )
    if "ra_crisis_events" not in existing:
        op.create_table(
            "ra_crisis_events",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("ref_no", sa.String(20), nullable=False, unique=True),
            sa.Column("hazard_code", sa.String(8), nullable=False, index=True),
            sa.Column(
                "location_id",
                sa.Integer(),
                sa.ForeignKey("ra_locations.id", ondelete="SET NULL"),
                nullable=True,
                index=True,
            ),
            sa.Column("latitude", sa.Numeric(9, 6), nullable=False),
            sa.Column("longitude", sa.Numeric(9, 6), nullable=False),
            sa.Column("radius_m", sa.Integer(), nullable=False),
            sa.Column("description", sa.Text(), nullable=True),
            sa.Column("started_at", sa.DateTime(), nullable=False),
            sa.Column("status", sa.String(8), nullable=False, server_default="open", index=True),
            sa.Column("closed_at", sa.DateTime(), nullable=True),
            sa.Column("closed_by_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
            sa.Column("closing_note", sa.Text(), nullable=True),
            sa.Column("declared_by_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
            sa.Column("updated_by_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        )
    if "ra_crisis_updates" not in existing:
        op.create_table(
            "ra_crisis_updates",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column(
                "event_id",
                sa.Integer(),
                sa.ForeignKey("ra_crisis_events.id", ondelete="CASCADE"),
                nullable=False,
                index=True,
            ),
            sa.Column("action", sa.String(16), nullable=False),
            sa.Column("note", sa.Text(), nullable=True),
            sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        )


def _seed_playbook(conn):
    for code, phases in STARTER.items():
        if conn.execute(
            sa.text("SELECT 1 FROM ra_playbooks WHERE hazard_code = :c"), {"c": code}
        ).scalar():
            continue
        conn.execute(
            sa.text("INSERT INTO ra_playbooks (hazard_code, reviewed) VALUES (:c, 0)"), {"c": code}
        )
        playbook_id = conn.execute(
            sa.text("SELECT id FROM ra_playbooks WHERE hazard_code = :c"), {"c": code}
        ).scalar()
        for order, phase in enumerate(PHASES):
            for seq, text in enumerate(phases.get(phase, []), start=1):
                conn.execute(
                    sa.text(
                        "INSERT INTO ra_playbook_steps (playbook_id, phase, phase_order, seq, text)"
                        " VALUES (:p, :ph, :o, :s, :t)"
                    ),
                    {"p": playbook_id, "ph": phase, "o": order, "s": seq, "t": text},
                )


def _access(conn):
    if "permissions" not in _tables():
        return
    for code, description in PERMISSIONS:
        if not _id(conn, "permissions", code):
            conn.execute(
                sa.text(
                    "INSERT INTO permissions (code, module, description) VALUES (:c, 'ra', :d)"
                ),
                {"c": code, "d": description},
            )
    for role, codes in GRANTS.items():
        role_id = _id(conn, "roles", role)
        if not role_id:
            continue
        for code in codes:
            perm_id = _id(conn, "permissions", code)
            exists = conn.execute(
                sa.text("SELECT 1 FROM role_permissions WHERE role_id = :r AND permission_id = :p"),
                {"r": role_id, "p": perm_id},
            ).scalar()
            if not exists:
                conn.execute(
                    sa.text(
                        "INSERT INTO role_permissions (role_id, permission_id) VALUES (:r, :p)"
                    ),
                    {"r": role_id, "p": perm_id},
                )
    for code, label, icon, route, parent, order, perm in MENUS:
        if _id(conn, "menus", code):
            continue
        if parent and not _id(conn, "menus", parent):
            continue
        conn.execute(
            sa.text(
                "INSERT INTO menus (code, label, icon, route, parent_id, sort_order, permission_id,"
                " is_active) VALUES (:c, :l, :i, :r, :pa, :o, :pe, 1)"
            ),
            {
                "c": code,
                "l": label,
                "i": icon,
                "r": route,
                "pa": _id(conn, "menus", parent) if parent else None,
                "o": order,
                "pe": _id(conn, "permissions", perm) if perm else None,
            },
        )
    conn.execute(sa.text("UPDATE users SET permissions_version = permissions_version + 1"))


def upgrade():
    _schema()
    conn = op.get_bind()
    _seed_playbook(conn)
    _access(conn)


def downgrade():
    conn = op.get_bind()
    for code, *_rest in reversed(MENUS):
        conn.execute(sa.text("DELETE FROM menus WHERE code = :c"), {"c": code})
    for code, _description in PERMISSIONS:
        perm_id = _id(conn, "permissions", code)
        if perm_id:
            conn.execute(
                sa.text("DELETE FROM role_permissions WHERE permission_id = :p"), {"p": perm_id}
            )
            conn.execute(sa.text("DELETE FROM permissions WHERE id = :p"), {"p": perm_id})
    conn.execute(sa.text("UPDATE users SET permissions_version = permissions_version + 1"))
    existing = _tables()
    for table in ("ra_crisis_updates", "ra_crisis_events", "ra_playbook_steps", "ra_playbooks"):
        if table in existing:
            op.drop_table(table)
