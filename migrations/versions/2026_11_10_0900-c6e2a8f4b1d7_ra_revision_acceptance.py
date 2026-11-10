"""RA revision acceptance: Need revision until the assessor accepts a return

- ra_assessments.revision_accepted_at, revision_accepted_by_id (users, SET NULL) and
  revision_reminded_at. A returned draft is Need revision until its assessor accepts the notice
  (In revision); it can't be edited before, and the assessor is reminded each working day.
- Drafts returned before this upgrade are being worked on already: they count as accepted when
  they were returned (In revision), so nobody is locked out by the upgrade.

Revision ID: c6e2a8f4b1d7
Revises: b5e9c3a7d2f4
Create Date: 2026-11-10 09:00:00.000000

MySQL commits DDL immediately, so every step checks what is already there.
"""

import sqlalchemy as sa
from alembic import op

revision = "c6e2a8f4b1d7"
down_revision = "b5e9c3a7d2f4"
branch_labels = None
depends_on = None

TABLE = "ra_assessments"
FK = "fk_ra_assessments_revision_accepted_by_id_users"


def _columns() -> set[str]:
    return {column["name"] for column in sa.inspect(op.get_bind()).get_columns(TABLE)}


def _foreign_keys() -> set[str]:
    return {fk["name"] for fk in sa.inspect(op.get_bind()).get_foreign_keys(TABLE) if fk["name"]}


def upgrade() -> None:
    columns = _columns()
    if "revision_accepted_at" not in columns:
        op.add_column(TABLE, sa.Column("revision_accepted_at", sa.DateTime(), nullable=True))
    if "revision_accepted_by_id" not in columns:
        op.add_column(TABLE, sa.Column("revision_accepted_by_id", sa.Integer(), nullable=True))
    if "revision_reminded_at" not in columns:
        op.add_column(TABLE, sa.Column("revision_reminded_at", sa.DateTime(), nullable=True))
    if op.get_bind().dialect.name != "sqlite" and FK not in _foreign_keys():
        op.create_foreign_key(
            FK, TABLE, "users", ["revision_accepted_by_id"], ["id"], ondelete="SET NULL"
        )
    # Returned before the upgrade: already being worked on, so accepted when returned.
    op.execute(
        sa.text(
            "UPDATE ra_assessments SET revision_accepted_at = returned_at "
            "WHERE status = 'draft' AND returned_at IS NOT NULL AND revision_accepted_at IS NULL"
        )
    )


def downgrade() -> None:
    if op.get_bind().dialect.name != "sqlite" and FK in _foreign_keys():
        op.drop_constraint(FK, TABLE, type_="foreignkey")
    columns = _columns()
    for column in ("revision_reminded_at", "revision_accepted_by_id", "revision_accepted_at"):
        if column in columns:
            op.drop_column(TABLE, column)
