"""RA configuration versions named like SCCA's: V.4, RA HO Tools V.4

- Codes lose their zero padding, as SCCA's (V4.3, V4.4): V.04 → V.4, V.05 → V.5, in each kind.
  Assessments point at their version by id, so nothing else moves.
- Those versions are named after the tool and the code: RA HO Tools V.4 (RA) and RA Branch
  Tools V.4 (RA Branch). A new draft takes the next code and the name with it (V.5).

Revision ID: f9b3d7a1c5e2
Revises: e8a2c6f0b4d9
Create Date: 2026-11-23 10:00:00.000000

Downgrade puts the padding back (V.4 → V.04). The old names don't come back.
"""

import re

import sqlalchemy as sa
from alembic import op

revision = "f9b3d7a1c5e2"
down_revision = "e8a2c6f0b4d9"
branch_labels = None
depends_on = None

TABLE = "ra_formula_versions"
TOOL_NAMES = {"head_office": "RA HO Tools", "branch": "RA Branch Tools"}
versions = sa.table(
    TABLE,
    sa.column("id", sa.Integer),
    sa.column("kind", sa.String),
    sa.column("code", sa.String),
    sa.column("name", sa.String),
)


def _rows():
    bind = op.get_bind()
    if TABLE not in sa.inspect(bind).get_table_names():
        return bind, []
    return bind, list(bind.execute(sa.select(versions.c.id, versions.c.kind, versions.c.code)))


def upgrade():
    bind, rows = _rows()
    taken = {(row.kind, row.code) for row in rows}
    for row in rows:
        found = re.fullmatch(r"V\.0+(\d+)", row.code or "")
        if not found:
            continue
        code = f"V.{int(found.group(1))}"
        if (row.kind, code) in taken:
            continue
        taken.add((row.kind, code))
        bind.execute(
            versions.update()
            .where(versions.c.id == row.id)
            .values(code=code, name=f"{TOOL_NAMES.get(row.kind, 'RA Tools')} {code}")
        )


def downgrade():
    bind, rows = _rows()
    taken = {(row.kind, row.code) for row in rows}
    for row in rows:
        found = re.fullmatch(r"V\.(\d)", row.code or "")
        if not found:
            continue
        code = f"V.{int(found.group(1)):02d}"
        if (row.kind, code) in taken:
            continue
        bind.execute(versions.update().where(versions.c.id == row.id).values(code=code))
