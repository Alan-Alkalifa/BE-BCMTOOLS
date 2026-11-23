"""Master data, and the MTD master of BIANCA

- Table bianca_mtds: the MTD choices of the BIA (Expected MTD in Part 2a, upstream / downstream
  MTD in Part 2b), with the Business Function Category and the length in hours of each. Seeded
  with the lists of the BIA workbook (MST_MTD Time, BIA Category).
- Administration > Master data (/masterdata) lists the masters; it replaces the Master building
  menu item (/admin/buildings): the building master is now /masterdata/masterbuilding. The new
  menu is added by `flask rbac sync`, which runs after the migrations.
- Permissions masterdata.access (granted to every role that holds location.master, so who saw
  Master building still does) and master.mtd.manage (granted to BCM Admin).

Revision ID: e7d1b4f9a6c2
Revises: a8d4e2f6c1b3
Create Date: 2026-11-17 16:00:00.000000

MySQL commits DDL immediately, so every step checks what is already there.
"""

import sqlalchemy as sa
from alembic import op

revision = "e7d1b4f9a6c2"
down_revision = "a8d4e2f6c1b3"
branch_labels = None
depends_on = None

TABLE = "bianca_mtds"
PERMISSIONS = {
    "masterdata.access": (
        "See Administration > Master data and read its masters (Master MTD; Master building"
        " also needs location.master)"
    ),
    "master.mtd.manage": "Add and change the MTD choices of BIANCA (Master MTD)",
}
OLD_MENU = "admin.buildings"
NEW_MENU = "admin.masterdata"

BC, IM, OT = "Business Critical", "Important", "Others"
# (code, name, category, hours, for_it, for_non_it, description): the workbook's lists.
MTDS = [
    ("1hour", "1 hour", BC, 1, True, True, None),
    ("2hours", "2 hours", BC, 2, True, True, None),
    ("3hours", "3 hours", BC, 3, True, True, None),
    ("4hours", "4 hours", BC, 4, True, True, None),
    ("6hours", "6 hours", IM, 6, True, True, None),
    ("8hours", "8 hours", IM, 8, True, True, None),
    ("12hours", "12 hours", IM, 12, True, True, None),
    ("13hours", "13 hours", IM, 13, True, True, None),
    ("1day", "1 day", IM, 24, True, True, None),
    ("2days", "2 days", OT, 48, True, True, None),
    ("3days", "3 days", OT, 72, True, True, None),
    ("1week", "1 week", OT, 168, True, True, None),
    ("2weeks", "2 weeks", OT, 336, True, True, None),
    ("3weeks", "3 weeks", OT, 504, True, True, None),
    ("4weeks", "4 weeks", OT, 672, True, True, None),
    ("na", "NA", None, None, False, True, "No upstream / downstream, or it has no MTD."),
    ("sla", "SLA", None, None, False, True, "Bound by the SLA in the agreement (Part 2b)."),
]


def _tables() -> set[str]:
    return set(sa.inspect(op.get_bind()).get_table_names())


def _create_table() -> None:
    if TABLE in _tables():
        return
    op.create_table(
        TABLE,
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("code", sa.String(32), nullable=False),
        sa.Column("name", sa.String(64), nullable=False),
        sa.Column("category", sa.String(32), nullable=True),
        sa.Column("hours", sa.Numeric(8, 2), nullable=True),
        sa.Column("for_it", sa.Boolean(), nullable=False, server_default="1"),
        sa.Column("for_non_it", sa.Boolean(), nullable=False, server_default="1"),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("sort_order", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default="1"),
        sa.Column(
            "created_by_id",
            sa.Integer(),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "updated_by_id",
            sa.Integer(),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("code"),
        sa.UniqueConstraint("name"),
    )


def _seed() -> None:
    conn = op.get_bind()
    if conn.execute(sa.text(f"SELECT COUNT(*) FROM {TABLE}")).scalar():  # noqa: S608
        return
    rows = [
        {
            "code": code,
            "name": name,
            "category": category,
            "hours": hours,
            "for_it": for_it,
            "for_non_it": for_non_it,
            "description": description,
            "sort_order": order,
            "is_active": True,
        }
        for order, (code, name, category, hours, for_it, for_non_it, description) in enumerate(
            MTDS, 1
        )
    ]
    op.bulk_insert(sa.table(TABLE, *(sa.column(key) for key in rows[0])), rows)


def _permission_id(conn, code: str):
    return conn.execute(sa.text("SELECT id FROM permissions WHERE code = :c"), {"c": code}).scalar()


def _grant(conn, role_ids, perm_id) -> None:
    for role_id in role_ids:
        granted = conn.execute(
            sa.text("SELECT 1 FROM role_permissions WHERE role_id = :r AND permission_id = :p"),
            {"r": role_id, "p": perm_id},
        ).scalar()
        if not granted:
            conn.execute(
                sa.text("INSERT INTO role_permissions (role_id, permission_id) VALUES (:r, :p)"),
                {"r": role_id, "p": perm_id},
            )


def _access() -> None:
    if not {"permissions", "roles", "role_permissions"} <= _tables():
        return
    conn = op.get_bind()
    for code, description in PERMISSIONS.items():
        if not _permission_id(conn, code):
            conn.execute(
                sa.text(
                    "INSERT INTO permissions (code, module, description)"
                    " VALUES (:c, 'masterdata', :d)"
                ),
                {"c": code, "d": description},
            )
    # The parallel Sites migration may already have renamed the building permission.
    holders = conn.execute(
        sa.text(
            "SELECT DISTINCT rp.role_id FROM role_permissions rp"
            " JOIN permissions p ON p.id = rp.permission_id"
            " WHERE p.code IN ('location.master', 'sites.master')"
        )
    ).scalars().all()
    _grant(conn, holders, _permission_id(conn, "masterdata.access"))
    bcm_admin = conn.execute(sa.text("SELECT id FROM roles WHERE code = 'bcm_admin'")).scalars()
    _grant(conn, list(bcm_admin), _permission_id(conn, "master.mtd.manage"))
    if "menus" in _tables():
        conn.execute(sa.text("DELETE FROM menus WHERE code = :c"), {"c": OLD_MENU})
    if "users" in _tables():
        conn.execute(sa.text("UPDATE users SET permissions_version = permissions_version + 1"))


def upgrade():
    _create_table()
    _seed()
    _access()


def downgrade():
    conn = op.get_bind()
    tables = _tables()
    if "menus" in tables:
        conn.execute(sa.text("DELETE FROM menus WHERE code = :c"), {"c": NEW_MENU})
    if "permissions" in tables:
        for code in PERMISSIONS:
            perm_id = _permission_id(conn, code)
            if not perm_id:
                continue
            if "role_permissions" in tables:
                conn.execute(
                    sa.text("DELETE FROM role_permissions WHERE permission_id = :p"),
                    {"p": perm_id},
                )
            conn.execute(sa.text("DELETE FROM permissions WHERE id = :p"), {"p": perm_id})
    if TABLE in tables:
        op.drop_table(TABLE)
