"""RA access scope and the location's organization, like SCCA's

- ra_locations: sub_directorate, division and department beside directorate (the HR fields of
  the user master). A branch's Sub Directorate is its region, filled in here.
- ra_access_rules: RA configuration > Access scope, seeded with *Directorate heads* (D-1 and
  D-2, own directorate, head office and branches, Annual review and Structural change,
  generate), as SCCA's default rule.
- Permissions ra.monitor and ra_branch.monitor (see every RA in Monitoring, like scca.monitor),
  granted to Administrator, BCM admin and BCM management.

Revision ID: e4b9c2a7f1d3
Revises: c3f8a1d6e2b9
Create Date: 2026-11-02 16:00:00.000000

MySQL commits DDL immediately, so every step checks what is already there.
"""

import sqlalchemy as sa
from alembic import op

revision = "e4b9c2a7f1d3"
down_revision = "c3f8a1d6e2b9"
branch_labels = None
depends_on = None

LOCATIONS = "ra_locations"
RULES = "ra_access_rules"
ORG_COLUMNS = ("sub_directorate", "division", "department")
DIRECTORATE_INDEX = "ix_ra_locations_directorate"
PERMISSIONS = (
    (
        "ra.monitor",
        "RA (head office): see every RA in Monitoring and work on any building's annual review"
        " (without it, Monitoring shows the RAs you take part in and your access scope)",
    ),
    (
        "ra_branch.monitor",
        "RA Branch: see every RA in Monitoring and work on any branch's annual review (without"
        " it, Monitoring shows the RAs you take part in and your access scope)",
    ),
)
ROLES = ("administrator", "bcm_admin", "bcm_management")


def _inspector():
    return sa.inspect(op.get_bind())


def _tables() -> set[str]:
    return set(_inspector().get_table_names())


def _columns(table: str) -> set[str]:
    return {column["name"] for column in _inspector().get_columns(table)}


def _indexes(table: str) -> set[str]:
    return {index["name"] for index in _inspector().get_indexes(table)}


def _id(conn, table, code):
    assert table in {"permissions", "roles"}
    query = f"SELECT id FROM {table} WHERE code = :c"  # noqa: S608 (table from the set above)
    return conn.execute(sa.text(query), {"c": code}).scalar()


def upgrade():
    present = _columns(LOCATIONS)
    for name in ORG_COLUMNS:
        if name not in present:
            op.add_column(LOCATIONS, sa.Column(name, sa.String(255), nullable=True))
    if DIRECTORATE_INDEX not in _indexes(LOCATIONS):
        op.create_index(DIRECTORATE_INDEX, LOCATIONS, ["directorate"])
    conn = op.get_bind()
    conn.execute(
        sa.text(
            "UPDATE ra_locations SET sub_directorate = region"
            " WHERE kind = 'branch' AND sub_directorate IS NULL AND region IS NOT NULL"
        )
    )

    if RULES not in _tables():
        rules = op.create_table(
            RULES,
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("name", sa.String(120), nullable=False),
            sa.Column("levels", sa.JSON(), nullable=False),
            sa.Column("directorates", sa.JSON(), nullable=False),
            sa.Column("kinds", sa.JSON(), nullable=False),
            sa.Column("reasons", sa.JSON(), nullable=False),
            sa.Column("renewal_statuses", sa.JSON(), nullable=False),
            sa.Column("can_generate", sa.Boolean(), nullable=False, server_default="0"),
            sa.Column("user_ids", sa.JSON(), nullable=False),
            sa.Column("valid_from", sa.Date(), nullable=True),
            sa.Column("valid_until", sa.Date(), nullable=True),
            sa.Column("is_active", sa.Boolean(), nullable=False, server_default="1"),
            sa.Column("sort_order", sa.Integer(), nullable=False, server_default="0"),
            sa.Column(
                "updated_by_id",
                sa.Integer(),
                sa.ForeignKey(
                    "users.id", name="fk_ra_access_rules_updated_by", ondelete="SET NULL"
                ),
                nullable=True,
            ),
            sa.Column("created_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
        )
        op.bulk_insert(
            rules,
            [
                {
                    "name": "Directorate heads",
                    "levels": ["D-1", "D-2"],
                    "directorates": [],
                    "kinds": [],
                    "reasons": ["annual_review", "structural_change"],
                    "renewal_statuses": [],
                    "can_generate": True,
                    "user_ids": [],
                    "is_active": True,
                    "sort_order": 0,
                }
            ],
        )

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
        perm_id = _id(conn, "permissions", code)
        for role in ROLES:
            role_id = _id(conn, "roles", role)
            if not role_id:
                continue
            granted = conn.execute(
                sa.text("SELECT 1 FROM role_permissions WHERE role_id = :r AND permission_id = :p"),
                {"r": role_id, "p": perm_id},
            ).scalar()
            if not granted:
                conn.execute(
                    sa.text(
                        "INSERT INTO role_permissions (role_id, permission_id) VALUES (:r, :p)"
                    ),
                    {"r": role_id, "p": perm_id},
                )
    conn.execute(sa.text("UPDATE users SET permissions_version = permissions_version + 1"))


def downgrade():
    conn = op.get_bind()
    if "permissions" in _tables():
        for code, _ in PERMISSIONS:
            perm_id = _id(conn, "permissions", code)
            if perm_id:
                conn.execute(
                    sa.text("DELETE FROM role_permissions WHERE permission_id = :p"),
                    {"p": perm_id},
                )
                conn.execute(sa.text("DELETE FROM permissions WHERE id = :p"), {"p": perm_id})
        conn.execute(sa.text("UPDATE users SET permissions_version = permissions_version + 1"))
    if RULES in _tables():
        op.drop_table(RULES)
    if DIRECTORATE_INDEX in _indexes(LOCATIONS):
        op.drop_index(DIRECTORATE_INDEX, table_name=LOCATIONS)
    present = _columns(LOCATIONS)
    for name in ORG_COLUMNS:
        if name in present:
            op.drop_column(LOCATIONS, name)
