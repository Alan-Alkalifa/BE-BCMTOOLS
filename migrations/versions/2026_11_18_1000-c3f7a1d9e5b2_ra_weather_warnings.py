"""BMKG's weather early warnings, on the building map and as history

- ra_weather_warnings: one row per BMKG nowcast CAP alert (peringatan dini cuaca), read with the
  earthquake poll (`flask ra poll-bmkg`, services/ra/weather.py): event, headline, province,
  severity, effective and expiry times (UTC), polygons, their bounding box and the pinned places
  inside when read.
- ra_settings: weather_enabled (on), weather_hazard (H06), weather_polled_at, weather_tried_at
  and weather_poll_error.

Revision ID: c3f7a1d9e5b2
Revises: b8e4f2a6c9d3
Create Date: 2026-11-18 10:00:00.000000

MySQL commits DDL immediately, so every step checks what is already there.
"""

import sqlalchemy as sa
from alembic import op

revision = "c3f7a1d9e5b2"
down_revision = "b8e4f2a6c9d3"
branch_labels = None
depends_on = None

TABLE = "ra_weather_warnings"
SETTINGS = "ra_settings"
INDEXES = (
    ("ix_ra_weather_warnings_code", ["code"]),
    ("ix_ra_weather_warnings_effective_at", ["effective_at"]),
    ("ix_ra_weather_warnings_expires_at", ["expires_at"]),
    ("ix_ra_weather_warnings_affects_places", ["affects_places"]),
)
SETTINGS_COLUMNS = (
    ("weather_enabled", sa.Boolean(), {"nullable": False, "server_default": "1"}),
    ("weather_hazard", sa.String(8), {"nullable": False, "server_default": "H06"}),
    ("weather_polled_at", sa.DateTime(), {"nullable": True}),
    ("weather_tried_at", sa.DateTime(), {"nullable": True}),
    ("weather_poll_error", sa.Text(), {"nullable": True}),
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
    if TABLE not in _tables():
        op.create_table(
            TABLE,
            sa.Column("id", sa.String(64), primary_key=True),
            sa.Column("code", sa.String(32), nullable=True),
            sa.Column("event", sa.String(255), nullable=True),
            sa.Column("headline", sa.String(500), nullable=True),
            sa.Column("description", sa.Text(), nullable=True),
            sa.Column("province", sa.String(255), nullable=True),
            sa.Column("severity", sa.String(16), nullable=True),
            sa.Column("urgency", sa.String(16), nullable=True),
            sa.Column("certainty", sa.String(16), nullable=True),
            sa.Column("sent_at", sa.DateTime(), nullable=True),
            sa.Column("effective_at", sa.DateTime(), nullable=False),
            sa.Column("expires_at", sa.DateTime(), nullable=False),
            sa.Column("polygons", sa.JSON(), nullable=False),
            sa.Column("min_lat", sa.Numeric(9, 6), nullable=False),
            sa.Column("max_lat", sa.Numeric(9, 6), nullable=False),
            sa.Column("min_lon", sa.Numeric(9, 6), nullable=False),
            sa.Column("max_lon", sa.Numeric(9, 6), nullable=False),
            sa.Column("location_ids", sa.JSON(), nullable=True),
            sa.Column("affects_places", sa.Boolean(), nullable=False, server_default="0"),
            sa.Column("infographic_url", sa.String(500), nullable=True),
            sa.Column("first_seen_at", sa.DateTime(), nullable=False),
        )
    present = _indexes(TABLE)
    for name, columns in INDEXES:
        if name not in present:
            op.create_index(name, TABLE, columns)
    if SETTINGS in _tables():
        have = _columns(SETTINGS)
        for name, kind, options in SETTINGS_COLUMNS:
            if name not in have:
                op.add_column(SETTINGS, sa.Column(name, kind, **options))


def downgrade():
    if SETTINGS in _tables():
        have = _columns(SETTINGS)
        for name, _kind, _options in reversed(SETTINGS_COLUMNS):
            if name in have:
                op.drop_column(SETTINGS, name)
    if TABLE in _tables():
        op.drop_table(TABLE)
