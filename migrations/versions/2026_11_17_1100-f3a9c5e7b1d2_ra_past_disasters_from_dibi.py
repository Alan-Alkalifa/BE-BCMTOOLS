"""Past disasters from BNPB's DIBI, to suggest an RA hazard's Historical of occurrence

- ra_past_disasters: one row per DIBI record (dibi.bnpb.go.id), read by `flask ra sync-dibi` and,
  when due, by `flask ra run-reminders` (services/ra/dibi.py).
- ra_settings: dibi_enabled (on), dibi_every_days (7), dibi_years (10, the workbook's window),
  dibi_hazards (the RA hazard of each DIBI category, empty for the defaults), dibi_synced_at,
  dibi_tried_at and dibi_error.

Revision ID: f3a9c5e7b1d2
Revises: c5a8e1d3f7b2
Create Date: 2026-11-17 11:00:00.000000

MySQL commits DDL immediately, so every step checks what is already there.
"""

import sqlalchemy as sa
from alembic import op

revision = "f3a9c5e7b1d2"
down_revision = "c5a8e1d3f7b2"
branch_labels = None
depends_on = None

TABLE = "ra_past_disasters"
SETTINGS = "ra_settings"
INDEXES = (
    ("ix_ra_past_disasters_occurred_at", ["occurred_at"]),
    ("ix_ra_past_disasters_year", ["year"]),
    ("ix_ra_past_disasters_regency_key", ["regency_key"]),
    ("ix_ra_past_disasters_category", ["category"]),
)
SETTINGS_COLUMNS = (
    ("dibi_enabled", sa.Boolean(), {"nullable": False, "server_default": "1"}),
    ("dibi_every_days", sa.Integer(), {"nullable": False, "server_default": "7"}),
    ("dibi_years", sa.Integer(), {"nullable": False, "server_default": "10"}),
    ("dibi_hazards", sa.JSON(), {"nullable": True}),
    ("dibi_synced_at", sa.DateTime(), {"nullable": True}),
    ("dibi_tried_at", sa.DateTime(), {"nullable": True}),
    ("dibi_error", sa.Text(), {"nullable": True}),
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
            sa.Column("occurred_at", sa.DateTime(), nullable=False),
            sa.Column("year", sa.Integer(), nullable=False),
            sa.Column("province", sa.String(255), nullable=True),
            sa.Column("regency", sa.String(255), nullable=True),
            sa.Column("regency_code", sa.String(16), nullable=True),
            sa.Column("regency_key", sa.String(255), nullable=True),
            sa.Column("kind", sa.String(255), nullable=True),
            sa.Column("category", sa.String(255), nullable=True),
            sa.Column("is_disaster", sa.Boolean(), nullable=False, server_default="1"),
            sa.Column("events", sa.Integer(), nullable=False, server_default="1"),
            sa.Column("deaths", sa.Integer(), nullable=True),
            sa.Column("missing", sa.Integer(), nullable=True),
            sa.Column("injured", sa.Integer(), nullable=True),
            sa.Column("displaced", sa.Integer(), nullable=True),
            sa.Column("houses_damaged", sa.Integer(), nullable=True),
            sa.Column("synced_at", sa.DateTime(), nullable=False),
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
