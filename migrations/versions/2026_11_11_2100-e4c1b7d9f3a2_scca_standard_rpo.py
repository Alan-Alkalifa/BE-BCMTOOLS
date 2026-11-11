"""SCCA: the CIMBN standard's RPO

- scca_recovery_standards.rpo: a code of the version's RPO list. With it the CIMBN recovery
  architecture standard block of an SCCA comes entirely from SCCA configuration > Formula
  (read-only on the Recovery tab). Empty until BCM sets it.

Revision ID: e4c1b7d9f3a2
Revises: d8a4f2c6e1b9
Create Date: 2026-11-11 21:00:00.000000

MySQL commits DDL immediately, so every step checks what is already there.
"""

import sqlalchemy as sa
from alembic import op

revision = "e4c1b7d9f3a2"
down_revision = "d8a4f2c6e1b9"
branch_labels = None
depends_on = None

STANDARDS = "scca_recovery_standards"


def _columns(table: str) -> set[str]:
    return {column["name"] for column in sa.inspect(op.get_bind()).get_columns(table)}


def upgrade() -> None:
    if "rpo" not in _columns(STANDARDS):
        op.add_column(STANDARDS, sa.Column("rpo", sa.String(32), nullable=True))


def downgrade() -> None:
    if "rpo" in _columns(STANDARDS):
        op.drop_column(STANDARDS, "rpo")
