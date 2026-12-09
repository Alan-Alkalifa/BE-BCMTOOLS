"""The emergency places of every city, kept in one table

- ra_emergency_place_areas: one row per regency or city the places are read for.
- ra_emergency_places: one row per hospital, police station or fire station, with Geoapify's
  columns and the admin's columns (services/ra/emergency_places.py).
- ra_geoapify_usage: the Geoapify credits spent on a day.
- ra_settings: emergency_* (the night read) and sites_places_* (the Sites admin's values).

Revision ID: a7c9e1f3b5d7
Revises: 6faff7290aed
Create Date: 2026-12-09 10:00:00.000000

MySQL commits DDL immediately, so every step checks what is already there.
"""

import sqlalchemy as sa
from alembic import op

revision = "a7c9e1f3b5d7"
down_revision = "6faff7290aed"
branch_labels = None
depends_on = None

AREAS = "ra_emergency_place_areas"
PLACES = "ra_emergency_places"
USAGE = "ra_geoapify_usage"
SETTINGS = "ra_settings"
INDEXES = (
    (AREAS, "ix_ra_emergency_place_areas_read_at", ["read_at"]),
    (PLACES, "ix_ra_emergency_places_category", ["category"]),
    (PLACES, "ix_ra_emergency_places_area_id", ["area_id"]),
    (PLACES, "ix_ra_emergency_places_latitude", ["latitude"]),
    (PLACES, "ix_ra_emergency_places_updated_at", ["updated_at"]),
)
SETTINGS_COLUMNS = (
    ("emergency_night_enabled", sa.Boolean(), {"nullable": False, "server_default": "1"}),
    ("emergency_night_credits", sa.Integer(), {"nullable": False, "server_default": "1000"}),
    ("emergency_urgent_credits", sa.Integer(), {"nullable": False, "server_default": "300"}),
    ("emergency_refresh_days", sa.Integer(), {"nullable": False, "server_default": "30"}),
    ("emergency_read_at", sa.DateTime(), {"nullable": True}),
    ("emergency_tried_at", sa.DateTime(), {"nullable": True}),
    ("emergency_wait_until", sa.DateTime(), {"nullable": True}),
    ("emergency_error", sa.Text(), {"nullable": True}),
    ("sites_places_read_at", sa.DateTime(), {"nullable": True}),
    ("sites_places_full_at", sa.DateTime(), {"nullable": True}),
    ("sites_places_tried_at", sa.DateTime(), {"nullable": True}),
    ("sites_places_error", sa.Text(), {"nullable": True}),
)


def _inspector():
    return sa.inspect(op.get_bind())


def _tables() -> set[str]:
    return set(_inspector().get_table_names())


def _columns(table: str) -> set[str]:
    return {column["name"] for column in _inspector().get_columns(table)}


def _indexes(table: str) -> set[str]:
    return {index["name"] for index in _inspector().get_indexes(table)}


def upgrade():
    if AREAS not in _tables():
        op.create_table(
            AREAS,
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("key", sa.String(64), nullable=False),
            sa.Column("province", sa.String(255), nullable=False),
            sa.Column("city", sa.String(255), nullable=False),
            sa.Column("geoapify_place_id", sa.String(255), nullable=True),
            sa.Column("bbox", sa.JSON(), nullable=True),
            sa.Column("read_at", sa.DateTime(), nullable=True),
            sa.Column("tried_at", sa.DateTime(), nullable=True),
            sa.Column("error", sa.Text(), nullable=True),
            sa.Column("places", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("credits", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("due", sa.Boolean(), nullable=False, server_default="0"),
            sa.UniqueConstraint("key", name="uq_ra_emergency_place_areas_key"),
        )
    if PLACES not in _tables():
        op.create_table(
            PLACES,
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("osm_ref", sa.String(255), nullable=False),
            sa.Column("geoapify_place_id", sa.String(255), nullable=True),
            sa.Column("category", sa.String(16), nullable=False),
            sa.Column(
                "area_id",
                sa.Integer(),
                sa.ForeignKey(f"{AREAS}.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column("src_name", sa.String(255), nullable=True),
            sa.Column("src_address", sa.Text(), nullable=True),
            sa.Column("src_phone", sa.String(255), nullable=True),
            sa.Column("src_website", sa.String(500), nullable=True),
            sa.Column("latitude", sa.Numeric(9, 6), nullable=True),
            sa.Column("longitude", sa.Numeric(9, 6), nullable=True),
            sa.Column("first_seen_at", sa.DateTime(), nullable=True),
            sa.Column("last_seen_at", sa.DateTime(), nullable=True),
            sa.Column("missing_since", sa.DateTime(), nullable=True),
            sa.Column("name", sa.String(255), nullable=True),
            sa.Column("address", sa.Text(), nullable=True),
            sa.Column("phone", sa.String(255), nullable=True),
            sa.Column("notes", sa.Text(), nullable=True),
            sa.Column("status", sa.String(8), nullable=True),
            sa.Column("verified_by_name", sa.String(255), nullable=True),
            sa.Column("verified_at", sa.DateTime(), nullable=True),
            sa.Column("admin_updated_at", sa.DateTime(), nullable=True),
            sa.Column("admin_source", sa.String(16), nullable=True),
            sa.Column("updated_at", sa.DateTime(), nullable=True),
            sa.UniqueConstraint("osm_ref", name="uq_ra_emergency_places_osm_ref"),
        )
    if USAGE not in _tables():
        op.create_table(
            USAGE,
            sa.Column("day", sa.Date(), primary_key=True),
            sa.Column("credits", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("night", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("urgent", sa.Integer(), nullable=False, server_default="0"),
        )
    for table, name, columns in INDEXES:
        if name not in _indexes(table):
            op.create_index(name, table, columns)
    have = _columns(SETTINGS)
    for name, kind, options in SETTINGS_COLUMNS:
        if name not in have:
            op.add_column(SETTINGS, sa.Column(name, kind, **options))


def downgrade():
    # Nothing here is dropped: a place an administrator corrected must survive a rollback, and
    # the previous release ignores these tables and columns.
    pass
