"""SCCA: the CIMBN standard's HA, DR capacity and DR type; where an interdependency's values come from

- scca_recovery_standards.ha, dr_capacity, dr_type: what the CIMBN recovery architecture
  standard block of an SCCA is filled with, per category and configuration version (SCCA
  configuration > Formula). Empty until BCM sets them.
- scca_interdependencies.source_assessment_id (scca_assessments, SET NULL): the final SCCA of
  the upstream/downstream application its category, RTO, RPO and DR capacity were taken from.

Revision ID: d8a4f2c6e1b9
Revises: c6e2a8f4b1d7
Create Date: 2026-11-11 18:00:00.000000

MySQL commits DDL immediately, so every step checks what is already there.
"""

import sqlalchemy as sa
from alembic import op

revision = "d8a4f2c6e1b9"
down_revision = "c6e2a8f4b1d7"
branch_labels = None
depends_on = None

STANDARDS = "scca_recovery_standards"
LINKS = "scca_interdependencies"
FK = "fk_scca_interdependencies_source_assessment_id_scca_assessments"


def _columns(table: str) -> set[str]:
    return {column["name"] for column in sa.inspect(op.get_bind()).get_columns(table)}


def _foreign_keys(table: str) -> set[str]:
    return {fk["name"] for fk in sa.inspect(op.get_bind()).get_foreign_keys(table) if fk["name"]}


def upgrade() -> None:
    columns = _columns(STANDARDS)
    for name, length in (("ha", 64), ("dr_capacity", 32), ("dr_type", 32)):
        if name not in columns:
            op.add_column(STANDARDS, sa.Column(name, sa.String(length), nullable=True))
    if "source_assessment_id" not in _columns(LINKS):
        op.add_column(LINKS, sa.Column("source_assessment_id", sa.Integer(), nullable=True))
    if op.get_bind().dialect.name != "sqlite" and FK not in _foreign_keys(LINKS):
        op.create_foreign_key(
            FK, LINKS, "scca_assessments", ["source_assessment_id"], ["id"], ondelete="SET NULL"
        )


def downgrade() -> None:
    if op.get_bind().dialect.name != "sqlite" and FK in _foreign_keys(LINKS):
        op.drop_constraint(FK, LINKS, type_="foreignkey")
    if "source_assessment_id" in _columns(LINKS):
        op.drop_column(LINKS, "source_assessment_id")
    columns = _columns(STANDARDS)
    for name in ("dr_type", "dr_capacity", "ha"):
        if name in columns:
            op.drop_column(STANDARDS, name)
