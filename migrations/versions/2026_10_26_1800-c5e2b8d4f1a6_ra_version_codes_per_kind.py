"""RA configuration version codes V.04, V.05, …, numbered per kind

- The code is unique per kind (RA and RA Branch can both have V.04) instead of across both.
- Codes from the workbook revisions are renamed: 2025-r4 → V.04, 2025-r5 → V.05,
  branch-2025-r4 → V.04. Other codes are kept. Assessments point at the version by id, so
  nothing else changes.

Revision ID: c5e2b8d4f1a6
Revises: a7d3f9b2c5e8
Create Date: 2026-10-26 18:00:00.000000

MySQL commits DDL immediately, so every step checks what is already there.
"""

import re

import sqlalchemy as sa
from alembic import op

revision = "c5e2b8d4f1a6"
down_revision = "a7d3f9b2c5e8"
branch_labels = None
depends_on = None

TABLE = "ra_formula_versions"
KIND_CODE = "uq_ra_formula_versions_kind_code"
OLD = re.compile(r"^(?:branch-)?\d{4}-r(\d+)$")
NEW = re.compile(r"^V\.(\d+)$")


def _inspector():
    return sa.inspect(op.get_bind())


def _unique_on(columns: list[str]) -> list[str]:
    """Names of the unique constraints / indexes on exactly these columns."""
    inspector = _inspector()
    names = [
        row["name"]
        for row in inspector.get_unique_constraints(TABLE)
        if row["column_names"] == columns and row.get("name")
    ]
    names += [
        row["name"]
        for row in inspector.get_indexes(TABLE)
        if row.get("unique") and row["column_names"] == columns and row["name"] not in names
    ]
    return names


def _rename(conn, pattern, new_code) -> None:
    rows = conn.execute(sa.text(f"SELECT id, kind, code FROM {TABLE} ORDER BY id")).all()  # noqa: S608
    taken = {(kind, code) for _id, kind, code in rows}
    for row_id, kind, code in rows:
        match = pattern.match(code)
        if not match:
            continue
        code_new = new_code(kind, int(match.group(1)))
        if (kind, code_new) in taken or (pattern is NEW and code_new in {c for _k, c in taken}):
            continue
        conn.execute(
            sa.text(f"UPDATE {TABLE} SET code = :new WHERE id = :id"),  # noqa: S608
            {"new": code_new, "id": row_id},
        )
        taken.discard((kind, code))
        taken.add((kind, code_new))


def upgrade():
    for name in _unique_on(["code"]):
        op.drop_constraint(name, TABLE, type_="unique")
    if KIND_CODE not in _unique_on(["kind", "code"]):
        op.create_unique_constraint(KIND_CODE, TABLE, ["kind", "code"])
    _rename(op.get_bind(), OLD, lambda _kind, number: f"V.{number:02d}")


def downgrade():
    _rename(
        op.get_bind(),
        NEW,
        lambda kind, number: f"{'branch-' if kind == 'branch' else ''}2025-r{number}",
    )
    for name in _unique_on(["kind", "code"]):
        op.drop_constraint(name, TABLE, type_="unique")
    if not _unique_on(["code"]):
        op.create_unique_constraint("code", TABLE, ["code"])
