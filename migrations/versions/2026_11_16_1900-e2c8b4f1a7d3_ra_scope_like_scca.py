"""RA access scope like SCCA's, and what an Annual review renews

- ra_assessments.renewal_of_id (ra_assessments, SET NULL, indexed). The final RA an Annual
  review renews. The Annual reviews made before are linked to their building's last final RA
  made before them.
- ra_access_rules.risk_levels (the highest residual risk of the location's last final RA a rule
  opens, empty for every level) and contributor_levels (the levels a generated annual review's
  LICOM may have, D-2 for the rules made before).

Revision ID: e2c8b4f1a7d3
Revises: d9b2f5a7c3e1
Create Date: 2026-11-16 19:00:00.000000

MySQL commits DDL immediately, so every step checks what is already there.
"""

import json

import sqlalchemy as sa
from alembic import op

revision = "e2c8b4f1a7d3"
down_revision = "d9b2f5a7c3e1"
branch_labels = None
depends_on = None

ASSESSMENTS = "ra_assessments"
RULES = "ra_access_rules"
FK = "fk_ra_assessments_renewal_of_id_ra_assessments"
INDEX = "ix_ra_assessments_renewal_of_id"


def _inspector():
    return sa.inspect(op.get_bind())


def _tables() -> set[str]:
    return set(_inspector().get_table_names())


def _columns(table: str) -> set[str]:
    return {column["name"] for column in _inspector().get_columns(table)}


def _indexes(table: str) -> set[str]:
    return {index["name"] for index in _inspector().get_indexes(table)}


def _foreign_keys(table: str) -> set[str]:
    return {fk["name"] for fk in _inspector().get_foreign_keys(table) if fk["name"]}


def _link_annual_reviews(conn) -> None:
    """Each Annual review renews its building's last final RA made before it."""
    rows = conn.execute(
        sa.text(
            "SELECT id, location_id, status, reason FROM ra_assessments ORDER BY location_id, id"
        )
    ).all()
    final_by_location: dict[int, int] = {}
    for row_id, location_id, status, reason in rows:
        if reason == "annual_review" and location_id in final_by_location:
            conn.execute(
                sa.text(
                    "UPDATE ra_assessments SET renewal_of_id = :r"
                    " WHERE id = :i AND renewal_of_id IS NULL"
                ),
                {"r": final_by_location[location_id], "i": row_id},
            )
        if status == "approved":
            final_by_location[location_id] = row_id


def upgrade():
    conn = op.get_bind()
    if ASSESSMENTS in _tables():
        if "renewal_of_id" not in _columns(ASSESSMENTS):
            op.add_column(ASSESSMENTS, sa.Column("renewal_of_id", sa.Integer(), nullable=True))
        if INDEX not in _indexes(ASSESSMENTS):
            op.create_index(INDEX, ASSESSMENTS, ["renewal_of_id"])
        if conn.dialect.name != "sqlite" and FK not in _foreign_keys(ASSESSMENTS):
            op.create_foreign_key(
                FK, ASSESSMENTS, ASSESSMENTS, ["renewal_of_id"], ["id"], ondelete="SET NULL"
            )
        _link_annual_reviews(conn)
    if RULES in _tables():
        present = _columns(RULES)
        for name, value in (("risk_levels", []), ("contributor_levels", ["D-2"])):
            if name not in present:
                op.add_column(RULES, sa.Column(name, sa.JSON(), nullable=True))
            conn.execute(
                sa.text(f"UPDATE {RULES} SET {name} = :v WHERE {name} IS NULL"),  # noqa: S608
                {"v": json.dumps(value)},
            )
            with op.batch_alter_table(RULES) as batch:
                batch.alter_column(name, existing_type=sa.JSON(), nullable=False)


def downgrade():
    if RULES in _tables():
        present = _columns(RULES)
        for name in ("contributor_levels", "risk_levels"):
            if name in present:
                op.drop_column(RULES, name)
    if ASSESSMENTS in _tables():
        conn = op.get_bind()
        if conn.dialect.name != "sqlite" and FK in _foreign_keys(ASSESSMENTS):
            op.drop_constraint(FK, ASSESSMENTS, type_="foreignkey")
        if INDEX in _indexes(ASSESSMENTS):
            op.drop_index(INDEX, table_name=ASSESSMENTS)
        if "renewal_of_id" in _columns(ASSESSMENTS):
            op.drop_column(ASSESSMENTS, "renewal_of_id")
