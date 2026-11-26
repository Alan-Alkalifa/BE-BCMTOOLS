"""GDELT news places checked again with the stricter rule, and the GDACS types shown

- ra_gdelt_points: a news place now shows only when its article's headline names both the
  hazard and the place itself (services/ra/gdelt.py `check_titles`). The places already checked
  with the earlier rule (the hazard only) go back to "not checked" (title_ok null) and are
  checked again at the next runs. The downgrade leaves them as they are.
- ra_settings.gdacs_types: the GDACS event types shown on the map and the hazard page (null:
  all of them; services/ra/gdacs.py).

Revision ID: e5b9c3d7f1a4
Revises: d3e7a1b5c9f2
Create Date: 2026-11-24 15:00:00.000000
"""

import sqlalchemy as sa
from alembic import op

revision = "e5b9c3d7f1a4"
down_revision = "d3e7a1b5c9f2"
branch_labels = None
depends_on = None

POINTS = "ra_gdelt_points"
SETTINGS = "ra_settings"


def _columns(table: str) -> set[str]:
    return {column["name"] for column in sa.inspect(op.get_bind()).get_columns(table)}


def upgrade():
    bind = op.get_bind()
    tables = sa.inspect(bind).get_table_names()
    if POINTS in tables:
        bind.execute(sa.text(f"UPDATE {POINTS} SET title_ok = NULL"))  # noqa: S608 (a constant)
    if SETTINGS in tables and "gdacs_types" not in _columns(SETTINGS):
        op.add_column(SETTINGS, sa.Column("gdacs_types", sa.JSON(), nullable=True))


def downgrade():
    if SETTINGS in sa.inspect(op.get_bind()).get_table_names() and "gdacs_types" in _columns(
        SETTINGS
    ):
        op.drop_column(SETTINGS, "gdacs_types")
