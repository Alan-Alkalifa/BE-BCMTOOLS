"""RA buildings: region codes, user links, OpenStreetMap contacts and their lookups

- ra_locations.province_code, regency_code, district_code: the places picked from the region
  list (the names stay in province, city and district).
- ra_location_recovery_team.user_id and ra_location_call_tree.user_id: the BCM Tools user picked
  as the name (set to null when the user is deleted).
- ra_location_contacts.osm_ref: the OpenStreetMap element a contact came from.
- ra_settings.nearby_enabled, nearby_radius_km, nearby_per_kind: Sites configuration > Nearby
  emergency places.
- ra_wilayah_cache, ra_nearby_cache, ra_nearby_usage: the answers of the region list and of
  Overpass, and the day's calls.

Revision ID: f9b3d5a7c1e4
Revises: e7b1d4a9c2f6
Create Date: 2026-12-01 15:00:00

MySQL commits DDL immediately, so each step checks what is already there. The downgrade drops
the new columns and tables with what they hold: the names, phones and addresses stay, and the
caches fill again.
"""

import sqlalchemy as sa
from alembic import op

revision = "f9b3d5a7c1e4"
down_revision = "e7b1d4a9c2f6"
branch_labels = None
depends_on = None

LOCATIONS = "ra_locations"
CONTACTS = "ra_location_contacts"
SETTINGS = "ra_settings"
# table -> (foreign key, index) of its user_id
PEOPLE = {
    "ra_location_recovery_team": (
        "fk_ra_recovery_team_user",
        "ix_ra_location_recovery_team_user_id",
    ),
    "ra_location_call_tree": ("fk_ra_call_tree_user", "ix_ra_location_call_tree_user_id"),
}
CACHES = ("ra_wilayah_cache", "ra_nearby_cache", "ra_nearby_usage")


def _inspector():
    return sa.inspect(op.get_bind())


def _tables() -> set[str]:
    return set(_inspector().get_table_names())


def _columns(table: str) -> set[str]:
    return {column["name"] for column in _inspector().get_columns(table)}


def _added() -> dict[str, list[sa.Column]]:
    """The new columns of the existing tables (fresh objects on each call)."""
    return {
        LOCATIONS: [
            sa.Column("province_code", sa.String(2), nullable=True),
            sa.Column("regency_code", sa.String(5), nullable=True),
            sa.Column("district_code", sa.String(8), nullable=True),
        ],
        CONTACTS: [sa.Column("osm_ref", sa.String(32), nullable=True)],
        SETTINGS: [
            sa.Column("nearby_enabled", sa.Boolean(), server_default="1", nullable=False),
            sa.Column("nearby_radius_km", sa.Numeric(4, 1), server_default="5.0", nullable=False),
            sa.Column("nearby_per_kind", sa.Integer(), server_default="3", nullable=False),
        ],
    }


def upgrade():
    for table, columns in _added().items():
        present = _columns(table)
        for column in columns:
            if column.name not in present:
                op.add_column(table, column)

    for table, (key, index) in PEOPLE.items():
        if "user_id" not in _columns(table):
            op.add_column(table, sa.Column("user_id", sa.Integer(), nullable=True))
        if index not in {item["name"] for item in _inspector().get_indexes(table)}:
            op.create_index(index, table, ["user_id"])
        # SQLite can't add a constraint to a table; the model declares it for new databases.
        if op.get_bind().dialect.name != "sqlite":
            if key not in {item["name"] for item in _inspector().get_foreign_keys(table)}:
                op.create_foreign_key(key, table, "users", ["user_id"], ["id"], ondelete="SET NULL")

    tables = _tables()
    if "ra_wilayah_cache" not in tables:
        op.create_table(
            "ra_wilayah_cache",
            sa.Column("path", sa.String(64), primary_key=True),
            sa.Column("data", sa.JSON(), nullable=False),
            sa.Column("fetched_at", sa.DateTime(), nullable=False),
        )
    if "ra_nearby_cache" not in tables:
        op.create_table(
            "ra_nearby_cache",
            sa.Column("position", sa.String(48), primary_key=True),
            sa.Column("places", sa.JSON(), nullable=False),
            sa.Column("fetched_at", sa.DateTime(), nullable=False),
        )
    if "ra_nearby_usage" not in tables:
        op.create_table(
            "ra_nearby_usage",
            sa.Column("day", sa.Date(), primary_key=True),
            sa.Column("calls", sa.Integer(), server_default="0", nullable=False),
        )


def downgrade():
    tables = _tables()
    for table in CACHES:
        if table in tables:
            op.drop_table(table)

    for table, (key, index) in PEOPLE.items():
        if op.get_bind().dialect.name != "sqlite":
            if key in {item["name"] for item in _inspector().get_foreign_keys(table)}:
                op.drop_constraint(key, table, type_="foreignkey")
        if index in {item["name"] for item in _inspector().get_indexes(table)}:
            op.drop_index(index, table_name=table)
        if "user_id" in _columns(table):
            op.drop_column(table, "user_id")

    for table, columns in _added().items():
        present = _columns(table)
        for column in columns:
            if column.name in present:
                op.drop_column(table, column.name)
