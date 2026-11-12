"""SCCA migration: runs, and what marks a migrated SCCA

- scca_migration_runs: one row per run of Administration > SCCA migration (who, when, the
  result per workbook, and when it was undone).
- scca_assessments.migrated_at, migration_run_id, approved_outside_on, record_only: an SCCA
  brought in from a signed workbook, the day it was approved on paper, and whether it is a
  record of an older form (no ratings).

Revision ID: f7a3d5c9e2b1
Revises: e4c1b7d9f3a2
Create Date: 2026-11-12 09:00:00.000000

MySQL commits DDL immediately, so every step checks what is already there.
"""

import sqlalchemy as sa
from alembic import op

revision = "f7a3d5c9e2b1"
down_revision = "e4c1b7d9f3a2"
branch_labels = None
depends_on = None

RUNS = "scca_migration_runs"
SCCAS = "scca_assessments"
FK = "fk_scca_assessments_migration_run_id_scca_migration_runs"
INDEX = "ix_scca_assessments_migration_run_id"


def _inspector():
    return sa.inspect(op.get_bind())


def _columns(table: str) -> set[str]:
    return {column["name"] for column in _inspector().get_columns(table)}


def upgrade() -> None:
    if RUNS not in _inspector().get_table_names():
        op.create_table(
            RUNS,
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("created_by_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
            sa.Column("created_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
            sa.Column("imported", sa.Integer(), server_default="0", nullable=False),
            sa.Column("skipped", sa.Integer(), server_default="0", nullable=False),
            sa.Column("failed", sa.Integer(), server_default="0", nullable=False),
            sa.Column("result", sa.JSON(), nullable=True),
            sa.Column("finished", sa.Boolean(), server_default="0", nullable=False),
            sa.Column("undone_at", sa.DateTime(), nullable=True),
            sa.Column("undone_by_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
        )
    columns = _columns(SCCAS)
    if "migrated_at" not in columns:
        op.add_column(SCCAS, sa.Column("migrated_at", sa.DateTime(), nullable=True))
    if "migration_run_id" not in columns:
        op.add_column(SCCAS, sa.Column("migration_run_id", sa.Integer(), nullable=True))
    if "approved_outside_on" not in columns:
        op.add_column(SCCAS, sa.Column("approved_outside_on", sa.Date(), nullable=True))
    if "record_only" not in columns:
        op.add_column(
            SCCAS, sa.Column("record_only", sa.Boolean(), server_default="0", nullable=False)
        )
    if INDEX not in {index["name"] for index in _inspector().get_indexes(SCCAS)}:
        op.create_index(INDEX, SCCAS, ["migration_run_id"])
    if op.get_bind().dialect.name != "sqlite":
        names = {fk["name"] for fk in _inspector().get_foreign_keys(SCCAS)}
        if FK not in names:
            op.create_foreign_key(
                FK, SCCAS, RUNS, ["migration_run_id"], ["id"], ondelete="SET NULL"
            )


def downgrade() -> None:
    if op.get_bind().dialect.name != "sqlite":
        if FK in {fk["name"] for fk in _inspector().get_foreign_keys(SCCAS)}:
            op.drop_constraint(FK, SCCAS, type_="foreignkey")
    if INDEX in {index["name"] for index in _inspector().get_indexes(SCCAS)}:
        op.drop_index(INDEX, SCCAS)
    columns = _columns(SCCAS)
    for name in ("record_only", "approved_outside_on", "migration_run_id", "migrated_at"):
        if name in columns:
            op.drop_column(SCCAS, name)
    if RUNS in _inspector().get_table_names():
        op.drop_table(RUNS)
