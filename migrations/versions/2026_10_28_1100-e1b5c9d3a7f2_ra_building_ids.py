"""Building IDs: RA-HQ-0001… for head office buildings and RA-BR-0001… for branches

- ra_locations.code, unique. Existing buildings are numbered per kind in order of creation (id);
  new ones get the next number (services/ra/locations.py:next_code).
- ra_location_counters: the last number given per kind, so a deleted building's ID is never
  reused.

Revision ID: e1b5c9d3a7f2
Revises: d4a8c2f6b1e9
Create Date: 2026-10-28 11:00:00.000000

MySQL commits DDL immediately, so every step checks what is already there.
"""

import sqlalchemy as sa
from alembic import op

revision = "e1b5c9d3a7f2"
down_revision = "d4a8c2f6b1e9"
branch_labels = None
depends_on = None

TABLE = "ra_locations"
INDEX = "uq_ra_locations_code"
COUNTERS = "ra_location_counters"
PREFIXES = {"head_office": "RA-HQ", "branch": "RA-BR"}


def _inspector():
    return sa.inspect(op.get_bind())


def upgrade():
    if "code" not in {column["name"] for column in _inspector().get_columns(TABLE)}:
        op.add_column(TABLE, sa.Column("code", sa.String(16), nullable=True))
    conn = op.get_bind()
    for kind, prefix in PREFIXES.items():
        rows = conn.execute(
            sa.text(f"SELECT id, code FROM {TABLE} WHERE kind = :k ORDER BY id"),  # noqa: S608
            {"k": kind},
        ).all()
        taken = [code for _, code in rows if code]
        numbers = [
            int(code.rsplit("-", 1)[1]) for code in taken if code.rsplit("-", 1)[1].isdigit()
        ]
        number = max(numbers, default=0)
        for location_id, code in rows:
            if code:
                continue
            number += 1
            conn.execute(
                sa.text(f"UPDATE {TABLE} SET code = :c WHERE id = :i"),  # noqa: S608
                {"c": f"{prefix}-{number:04d}", "i": location_id},
            )
        if COUNTERS not in _inspector().get_table_names():
            op.create_table(
                COUNTERS,
                sa.Column("kind", sa.String(16), primary_key=True),
                sa.Column("last_number", sa.Integer(), nullable=False, server_default="0"),
            )
        given = conn.execute(
            sa.text(f"SELECT last_number FROM {COUNTERS} WHERE kind = :k"),  # noqa: S608
            {"k": kind},
        ).scalar()
        if given is None:
            conn.execute(
                sa.text(f"INSERT INTO {COUNTERS} (kind, last_number) VALUES (:k, :n)"),  # noqa: S608
                {"k": kind, "n": number},
            )
        elif given < number:
            conn.execute(
                sa.text(f"UPDATE {COUNTERS} SET last_number = :n WHERE kind = :k"),  # noqa: S608
                {"k": kind, "n": number},
            )
    if INDEX not in {index["name"] for index in _inspector().get_indexes(TABLE)}:
        op.create_index(INDEX, TABLE, ["code"], unique=True)


def downgrade():
    if COUNTERS in _inspector().get_table_names():
        op.drop_table(COUNTERS)
    if INDEX in {index["name"] for index in _inspector().get_indexes(TABLE)}:
        op.drop_index(INDEX, table_name=TABLE)
    if "code" in {column["name"] for column in _inspector().get_columns(TABLE)}:
        op.drop_column(TABLE, "code")
