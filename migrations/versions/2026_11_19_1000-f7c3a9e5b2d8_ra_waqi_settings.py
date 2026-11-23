"""WAQI's air quality stations on the building map: each station's area and the AQI limit

- ra_settings: waqi_radius_km (5.0), the area around a WAQI station, and waqi_threshold (101),
  the AQI from which a building inside that area counts as affected (Sites configuration > Past
  disasters). WAQI's readings themselves are never stored.

Revision ID: f7c3a9e5b2d8
Revises: e6b2f8a4c1d7
Create Date: 2026-11-19 10:00:00.000000

MySQL commits DDL immediately, so every step checks what is already there.
"""

import sqlalchemy as sa
from alembic import op

revision = "f7c3a9e5b2d8"
down_revision = "e6b2f8a4c1d7"
branch_labels = None
depends_on = None

SETTINGS = "ra_settings"
SETTINGS_COLUMNS = (
    ("waqi_radius_km", sa.Numeric(5, 1), {"nullable": False, "server_default": "5.0"}),
    ("waqi_threshold", sa.Integer(), {"nullable": False, "server_default": "101"}),
)


def _inspector():
    return sa.inspect(op.get_bind())


def _columns(table: str) -> set[str]:
    return {column["name"] for column in _inspector().get_columns(table)}


def upgrade():
    if SETTINGS in _inspector().get_table_names():
        have = _columns(SETTINGS)
        for name, kind, options in SETTINGS_COLUMNS:
            if name not in have:
                op.add_column(SETTINGS, sa.Column(name, kind, **options))


def downgrade():
    if SETTINGS in _inspector().get_table_names():
        have = _columns(SETTINGS)
        for name, _kind, _options in reversed(SETTINGS_COLUMNS):
            if name in have:
                op.drop_column(SETTINGS, name)
