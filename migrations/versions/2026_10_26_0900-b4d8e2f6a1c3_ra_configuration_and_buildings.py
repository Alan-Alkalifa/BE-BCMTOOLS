"""RA configuration versions, divisions, building address fields; Buildings and Building map

- ra_formula_versions get a status (draft / active / retired) with the publish trail, notes,
  the English sign-off statement and risk summary note, the hazards introduction, the building
  type description and the sign-off role titles. Existing versions: the active one of each kind
  stays active, the others are retired. Texts left empty use the defaults in the code.
- ra_divisions: the division list (name, MTD band, critical rating). Building units
  (ra_location_occupants) can pick one (division_id).
- ra_locations: province, city, district and zip code.
- Permissions ra.config.view / ra.config.manage / ra.config.publish, granted like the SCCA
  configuration ones, and the Administration > RA configuration menu.
- RA reminders like SCCA's: ra_settings gets the renewal notice days, the overdue repeat and
  the sending window (and who changed it); ra_signoffs gets last_reminded_at; ra_notices
  records each renewal / overdue notice sent.
- In the Locations menu group, Locations and Location map become Buildings and Building map
  (the group itself is labelled Location by d9e4a7c2b1f5); a label an admin changed is kept.

Revision ID: b4d8e2f6a1c3
Revises: 0a1b2c3d4e5f
Create Date: 2026-10-26 09:00:00.000000

MySQL commits DDL immediately, so every step checks what is already there.
"""

import sqlalchemy as sa
from alembic import op

revision = "b4d8e2f6a1c3"
down_revision = "0a1b2c3d4e5f"
branch_labels = None
depends_on = None

VERSIONS = "ra_formula_versions"


def _version_columns():
    return (
        sa.Column("status", sa.String(10), nullable=False, server_default="draft"),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("signoff_statement_en", sa.Text(), nullable=True),
        sa.Column("risk_summary_note_en", sa.Text(), nullable=True),
        sa.Column("hazard_intro", sa.Text(), nullable=True),
        sa.Column("type_description", sa.Text(), nullable=True),
        sa.Column("signoff_roles", sa.JSON(), nullable=True),
        sa.Column("requested_at", sa.DateTime(), nullable=True),
        sa.Column("published_at", sa.DateTime(), nullable=True),
    )


# column -> referenced table
VERSION_KEYS = {
    "based_on_id": "ra_formula_versions",
    "created_by_id": "users",
    "requested_by_id": "users",
    "published_by_id": "users",
}


def _settings_columns():
    return (
        # JSON without DEFAULT (MySQL limitation): filled in below.
        sa.Column("renewal_notice_days", sa.JSON(), nullable=True),
        sa.Column("overdue_repeat_days", sa.Integer(), nullable=False, server_default="30"),
        sa.Column("window_start_hour", sa.Integer(), nullable=False, server_default="8"),
        sa.Column("window_end_hour", sa.Integer(), nullable=False, server_default="17"),
        sa.Column(
            "updated_by_id",
            sa.Integer(),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("updated_at", sa.DateTime(), nullable=True, server_default=sa.func.now()),
    )


def _location_columns():
    return (
        sa.Column("province", sa.String(255), nullable=True),
        sa.Column("city", sa.String(255), nullable=True),
        sa.Column("district", sa.String(255), nullable=True),
        sa.Column("zip_code", sa.String(16), nullable=True),
    )


PERMISSIONS = (
    (
        "ra.config.view",
        "Read the RA configuration: hazards, guides, sign-off roles, texts, divisions, reminders",
    ),
    (
        "ra.config.manage",
        "Edit the draft RA configuration version, the divisions and the reminders; request the"
        " publish",
    ),
    (
        "ra.config.publish",
        "Approve the publish of an RA configuration version requested by someone else",
    ),
)
GRANTS = {
    "administrator": ("ra.config.view", "ra.config.manage", "ra.config.publish"),
    "bcm_admin": ("ra.config.view", "ra.config.manage", "ra.config.publish"),
    "bcm_management": ("ra.config.view",),
}
MENU = ("admin.ra_config", "RA configuration", "i-lucide-file-cog", "/admin/ra-config", "admin",
        48, "ra.config.view")  # fmt: skip
# menu code -> (old label, new label)
LABELS = {
    "locations.register": ("Locations", "Buildings"),
    "locations.map": ("Location map", "Building map"),
}
# permission code -> (old description, new description)
DESCRIPTIONS = {
    "ra.access": (
        "See the RA menus and the location map; open assessments and locations; sign off when"
        " assigned",
        "See the RA menus and the building map; open assessments and buildings; sign off when"
        " assigned",
    ),
    "ra.edit": (
        "Create and edit RA locations and assessments; delete what you created",
        "Create and edit RA buildings and assessments; delete what you created",
    ),
    "ra.manage": (
        "Delete any RA location or assessment, approve or return on behalf of a signer, edit the"
        " crisis guidebook",
        "Delete any RA building or assessment, approve or return on behalf of a signer, edit the"
        " crisis guidebook",
    ),
    "ra.crisis.declare": (
        "Declare, update and close crisis events on the location map",
        "Declare, update and close crisis events on the building map",
    ),
}


def _inspector():
    return sa.inspect(op.get_bind())


def _tables() -> set[str]:
    return set(_inspector().get_table_names())


def _columns(table: str) -> set[str]:
    return {column["name"] for column in _inspector().get_columns(table)}


def _indexes(table: str) -> set[str]:
    return {index["name"] for index in _inspector().get_indexes(table)}


def _id(conn, table, code):
    assert table in {"permissions", "roles", "menus"}
    query = f"SELECT id FROM {table} WHERE code = :c"  # noqa: S608 (table from the set above)
    return conn.execute(sa.text(query), {"c": code}).scalar()


def _drop_keys(table: str, columns: set[str]) -> None:
    # MySQL won't drop a column whose foreign key still exists: drop the key first.
    for fk in _inspector().get_foreign_keys(table):
        if set(fk["constrained_columns"]) & columns and fk.get("name"):
            op.drop_constraint(fk["name"], table, type_="foreignkey")


def _schema():
    existing = _columns(VERSIONS)
    for column in _version_columns():
        if column.name not in existing:
            op.add_column(VERSIONS, column)
    for name, target in VERSION_KEYS.items():
        if name not in existing:
            op.add_column(
                VERSIONS,
                sa.Column(name, sa.Integer(), sa.ForeignKey(f"{target}.id", ondelete="SET NULL")),
            )
    if "ix_ra_formula_versions_status" not in _indexes(VERSIONS):
        op.create_index("ix_ra_formula_versions_status", VERSIONS, ["status"])
    # Existing versions: the active one of each kind stays active, the others are retired.
    op.execute(
        f"UPDATE {VERSIONS} SET status = CASE WHEN is_active = 1 THEN 'active' ELSE 'retired' END"  # noqa: S608
        " WHERE status = 'draft'"
    )

    if "ra_divisions" not in _tables():
        op.create_table(
            "ra_divisions",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("name", sa.String(255), nullable=False, unique=True),
            sa.Column("mtd", sa.String(32), nullable=False),
            sa.Column("critical_rating", sa.String(32), nullable=False),
            sa.Column("is_active", sa.Boolean(), nullable=False, server_default="1"),
            sa.Column(
                "created_by_id",
                sa.Integer(),
                sa.ForeignKey("users.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        )
    occupants = "ra_location_occupants"
    if "division_id" not in _columns(occupants):
        op.add_column(
            occupants,
            sa.Column(
                "division_id",
                sa.Integer(),
                sa.ForeignKey("ra_divisions.id", ondelete="SET NULL"),
                nullable=True,
            ),
        )
    if "ix_ra_location_occupants_division_id" not in _indexes(occupants):
        op.create_index("ix_ra_location_occupants_division_id", occupants, ["division_id"])

    existing = _columns("ra_locations")
    for column in _location_columns():
        if column.name not in existing:
            op.add_column("ra_locations", column)

    existing = _columns("ra_settings")
    for column in _settings_columns():
        if column.name not in existing:
            op.add_column("ra_settings", column)
    op.execute("UPDATE ra_settings SET renewal_notice_days = '[90, 30, 7]'"
               " WHERE renewal_notice_days IS NULL")  # fmt: skip
    if "last_reminded_at" not in _columns("ra_signoffs"):
        op.add_column("ra_signoffs", sa.Column("last_reminded_at", sa.DateTime(), nullable=True))
    if "ra_notices" not in _tables():
        op.create_table(
            "ra_notices",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column(
                "assessment_id",
                sa.Integer(),
                sa.ForeignKey("ra_assessments.id", ondelete="CASCADE"),
                nullable=False,
                index=True,
            ),
            sa.Column("kind", sa.String(20), nullable=False),
            sa.Column("sent_at", sa.DateTime(), nullable=False),
            sa.Column("email_outbox_id", sa.Integer(), nullable=True),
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
    code, label, icon, route, parent, order, perm = MENU
    parent_id = _id(conn, "menus", parent)
    if parent_id and not _id(conn, "menus", code):
        conn.execute(
            sa.text(
                "INSERT INTO menus (code, label, icon, route, parent_id, sort_order,"
                " permission_id, is_active) VALUES (:c, :l, :i, :r, :pa, :o, :pe, 1)"
            ),
            {"c": code, "l": label, "i": icon, "r": route, "pa": parent_id, "o": order,
             "pe": _id(conn, "permissions", perm)},
        )  # fmt: skip
    conn.execute(sa.text("UPDATE users SET permissions_version = permissions_version + 1"))


def _relabel(conn, forward: bool):
    if "menus" in _tables():
        for code, (old, new) in LABELS.items():
            before, after = (old, new) if forward else (new, old)
            conn.execute(
                sa.text("UPDATE menus SET label = :after WHERE code = :c AND label = :before"),
                {"c": code, "before": before, "after": after},
            )
    if "permissions" in _tables():
        for code, (old, new) in DESCRIPTIONS.items():
            before, after = (old, new) if forward else (new, old)
            conn.execute(
                sa.text(
                    "UPDATE permissions SET description = :after"
                    " WHERE code = :c AND description = :before"
                ),
                {"c": code, "before": before, "after": after},
            )


def upgrade():
    _schema()
    conn = op.get_bind()
    _access(conn)
    _relabel(conn, forward=True)


def downgrade():
    conn = op.get_bind()
    _relabel(conn, forward=False)
    conn.execute(sa.text("DELETE FROM menus WHERE code = :c"), {"c": MENU[0]})
    for code, _description in PERMISSIONS:
        perm_id = _id(conn, "permissions", code)
        if perm_id:
            conn.execute(
                sa.text("DELETE FROM role_permissions WHERE permission_id = :p"), {"p": perm_id}
            )
            conn.execute(sa.text("DELETE FROM permissions WHERE id = :p"), {"p": perm_id})
    conn.execute(sa.text("UPDATE users SET permissions_version = permissions_version + 1"))

    existing = _columns("ra_locations")
    for column in _location_columns():
        if column.name in existing:
            op.drop_column("ra_locations", column.name)

    if "ra_notices" in _tables():
        op.drop_table("ra_notices")
    if "last_reminded_at" in _columns("ra_signoffs"):
        op.drop_column("ra_signoffs", "last_reminded_at")
    existing = _columns("ra_settings")
    _drop_keys("ra_settings", {"updated_by_id"})
    for column in _settings_columns():
        if column.name in existing:
            op.drop_column("ra_settings", column.name)

    occupants = "ra_location_occupants"
    if "division_id" in _columns(occupants):
        _drop_keys(occupants, {"division_id"})
        if "ix_ra_location_occupants_division_id" in _indexes(occupants):
            op.drop_index("ix_ra_location_occupants_division_id", occupants)
        op.drop_column(occupants, "division_id")
    if "ra_divisions" in _tables():
        op.drop_table("ra_divisions")

    existing = _columns(VERSIONS)
    _drop_keys(VERSIONS, set(VERSION_KEYS))
    for name in VERSION_KEYS:
        if name in existing:
            op.drop_column(VERSIONS, name)
    if "ix_ra_formula_versions_status" in _indexes(VERSIONS):
        op.drop_index("ix_ra_formula_versions_status", VERSIONS)
    for column in _version_columns():
        if column.name in existing:
            op.drop_column(VERSIONS, column.name)
