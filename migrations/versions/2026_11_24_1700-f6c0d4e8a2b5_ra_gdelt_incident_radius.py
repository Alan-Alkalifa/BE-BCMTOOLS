"""GDELT news of incident hazards: their own radius

ra_settings.gdelt_incident_radius_km (2.0): the radius around a news place of an incident
hazard (Sites configuration > Disaster or incident), as an incident is local; disaster news keeps
gdelt_radius_km (services/ra/gdelt.py).

Revision ID: f6c0d4e8a2b5
Revises: e5b9c3d7f1a4
Create Date: 2026-11-24 17:00:00.000000
"""

import sqlalchemy as sa
from alembic import op

revision = "f6c0d4e8a2b5"
down_revision = "e5b9c3d7f1a4"
branch_labels = None
depends_on = None

SETTINGS = "ra_settings"
COLUMN = "gdelt_incident_radius_km"


def _columns() -> set[str]:
    return {column["name"] for column in sa.inspect(op.get_bind()).get_columns(SETTINGS)}


def _has_settings() -> bool:
    return SETTINGS in sa.inspect(op.get_bind()).get_table_names()


def upgrade():
    if _has_settings() and COLUMN not in _columns():
        op.add_column(
            SETTINGS,
            sa.Column(COLUMN, sa.Numeric(5, 1), nullable=False, server_default="2.0"),
        )


def downgrade():
    if _has_settings() and COLUMN in _columns():
        op.drop_column(SETTINGS, COLUMN)
