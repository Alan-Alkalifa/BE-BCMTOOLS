"""The disasters and incidents declared in the Sites app, for the RA hazard page

- ra_sites_crises: one row per Sites crisis reference (services/ra/sites_crises.py).
- ra_sites_crisis_locations: the BCM Tools buildings each affected, with the distance.
- ra_settings: sites_crises_* (on, every 30 minutes) with the read times, the last error and the
  unknown building ids skipped.

Revision ID: c3e5a7b9d1f2
Revises: b9d1f3a5c7e0
Create Date: 2026-12-04 10:00:00.000000

MySQL commits DDL immediately, so every step checks what is already there.
"""

import sqlalchemy as sa
from alembic import op

revision = "c3e5a7b9d1f2"
down_revision = "b9d1f3a5c7e0"
branch_labels = None
depends_on = None

CRISES = "ra_sites_crises"
PLACES = "ra_sites_crisis_locations"
SETTINGS = "ra_settings"
INDEXES = (
    (CRISES, "ix_ra_sites_crises_hazard_code", ["hazard_code"]),
    (CRISES, "ix_ra_sites_crises_started_at", ["started_at"]),
    (PLACES, "ix_ra_sites_crisis_locations_crisis_id", ["crisis_id"]),
    (PLACES, "ix_ra_sites_crisis_locations_location_id", ["location_id"]),
)
SETTINGS_COLUMNS = (
    ("sites_crises_enabled", sa.Boolean(), {"nullable": False, "server_default": "1"}),
    ("sites_crises_every_minutes", sa.Integer(), {"nullable": False, "server_default": "30"}),
    ("sites_crises_read_at", sa.DateTime(), {"nullable": True}),
    ("sites_crises_full_at", sa.DateTime(), {"nullable": True}),
    ("sites_crises_tried_at", sa.DateTime(), {"nullable": True}),
    ("sites_crises_error", sa.Text(), {"nullable": True}),
    ("sites_crises_skipped", sa.Integer(), {"nullable": False, "server_default": "0"}),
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
    tables = _tables()
    if CRISES not in tables:
        op.create_table(
            CRISES,
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("ref_no", sa.String(20), nullable=False),
            sa.Column("type", sa.String(8), nullable=False),
            sa.Column("hazard_code", sa.String(8), nullable=False),
            sa.Column("hazard_name", sa.String(255), nullable=True),
            sa.Column("status", sa.String(8), nullable=False),
            sa.Column("started_at", sa.DateTime(), nullable=False),
            sa.Column("closed_at", sa.DateTime(), nullable=True),
            sa.Column("latitude", sa.Numeric(9, 6), nullable=False),
            sa.Column("longitude", sa.Numeric(9, 6), nullable=False),
            sa.Column("radius_m", sa.Integer(), nullable=False),
            sa.Column("description", sa.Text(), nullable=True),
            sa.Column("magnitude", sa.Numeric(3, 1), nullable=True),
            sa.Column("url", sa.String(500), nullable=True),
            sa.Column("updated_at", sa.DateTime(), nullable=True),
            sa.Column("read_at", sa.DateTime(), nullable=False),
            sa.UniqueConstraint("ref_no", name="uq_ra_sites_crises_ref_no"),
        )
    if PLACES not in _tables():
        op.create_table(
            PLACES,
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column(
                "crisis_id",
                sa.Integer(),
                sa.ForeignKey(f"{CRISES}.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column(
                "location_id",
                sa.Integer(),
                sa.ForeignKey("ra_locations.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("distance_km", sa.Numeric(8, 2), nullable=False),
            sa.UniqueConstraint("crisis_id", "location_id", name="uq_ra_sites_crisis_locations"),
        )
    for table, name, columns in INDEXES:
        if name not in _indexes(table):
            op.create_index(name, table, columns)
    have = _columns(SETTINGS)
    for name, kind, options in SETTINGS_COLUMNS:
        if name not in have:
            op.add_column(SETTINGS, sa.Column(name, kind, **options))


def downgrade():
    have = _columns(SETTINGS)
    for name, _kind, _options in reversed(SETTINGS_COLUMNS):
        if name in have:
            op.drop_column(SETTINGS, name)
    tables = _tables()
    if PLACES in tables:
        op.drop_table(PLACES)
    if CRISES in tables:
        op.drop_table(CRISES)
