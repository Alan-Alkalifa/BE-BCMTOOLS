"""BMKG earthquakes: the alert radius follows the magnitude

The fixed alert radius (ra_settings.bmkg_alert_radius_km, 100 km) is dropped. Each earthquake's
radius is now e^(M / 1.01 - 0.13) km (services/ra/bmkg.py, alert_radius_km): about 124 km at
M5.0, 334 km at M6.0, 899 km at M7.0.

Revision ID: e8a2c6f0b4d9
Revises: d2f6a8c4e0b5
Create Date: 2026-11-19 16:00:00.000000

MySQL commits DDL immediately, so every step checks what is already there. Downgrade puts the
column back at 100 km.
"""

import sqlalchemy as sa
from alembic import op

revision = "e8a2c6f0b4d9"
down_revision = "d2f6a8c4e0b5"
branch_labels = None
depends_on = None

SETTINGS = "ra_settings"
COLUMN = "bmkg_alert_radius_km"


def _columns() -> set[str]:
    return {column["name"] for column in sa.inspect(op.get_bind()).get_columns(SETTINGS)}


def _has_table() -> bool:
    return SETTINGS in sa.inspect(op.get_bind()).get_table_names()


def upgrade():
    if _has_table() and COLUMN in _columns():
        op.drop_column(SETTINGS, COLUMN)


def downgrade():
    if _has_table() and COLUMN not in _columns():
        op.add_column(
            SETTINGS, sa.Column(COLUMN, sa.Integer(), nullable=False, server_default="100")
        )
