"""Building IDs: HO-0001… for head office buildings and BR-0001… for branches

Was RA-HQ-0001… and RA-BR-0001…. The numbers stay (RA-HQ-0012 becomes HO-0012), and so does
the counter per kind, so an ID is still never reused. Audit entries keep the ID as it was.

Revision ID: b7d2f9c4e1a8
Revises: a6c1e8b4d2f7
Create Date: 2026-11-11 20:00:00.000000
"""

import sqlalchemy as sa
from alembic import op

revision = "b7d2f9c4e1a8"
down_revision = "a6c1e8b4d2f7"
branch_labels = None
depends_on = None

TABLE = "ra_locations"
# (old prefix, new prefix)
PREFIXES = (("RA-HQ-", "HO-"), ("RA-BR-", "BR-"))


def _rename(forward: bool) -> None:
    conn = op.get_bind()
    if TABLE not in set(sa.inspect(conn).get_table_names()):
        return
    for old, new in PREFIXES:
        before, after = (old, new) if forward else (new, old)
        rows = conn.execute(
            sa.text(f"SELECT id, code FROM {TABLE} WHERE code LIKE :p"),  # noqa: S608
            {"p": f"{before}%"},
        ).all()
        for location_id, code in rows:
            conn.execute(
                sa.text(f"UPDATE {TABLE} SET code = :c WHERE id = :i"),  # noqa: S608
                {"c": after + code[len(before) :], "i": location_id},
            )


def upgrade():
    _rename(forward=True)


def downgrade():
    _rename(forward=False)
