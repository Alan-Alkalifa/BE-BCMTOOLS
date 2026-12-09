"""BIANCA: keep every organisation structure a BIA had (MoM 9 Dec)

An organisation structure that is replaced or removed stays, for audit and the report: when, by
whom and why it stopped being the current one.

Revision ID: c4e6a8b0d2f5
Revises: 83fb2861e39c
Create Date: 2026-12-09 10:00:00
"""

import sqlalchemy as sa
from alembic import op

revision = "c4e6a8b0d2f5"
down_revision = "83fb2861e39c"
branch_labels = None
depends_on = None

TABLE = "bianca_attachments"
FK = "fk_bianca_attachments_superseded_by_id_users"


def upgrade():
    op.add_column(TABLE, sa.Column("superseded_at", sa.DateTime(), nullable=True))
    op.add_column(TABLE, sa.Column("superseded_by_id", sa.Integer(), nullable=True))
    op.add_column(TABLE, sa.Column("superseded_reason", sa.String(length=10), nullable=True))
    op.create_foreign_key(FK, TABLE, "users", ["superseded_by_id"], ["id"])


def downgrade():
    # The versions kept since go with the columns: only the current ones stay.
    op.execute(
        sa.text(
            "DELETE FROM bianca_attachments"
            " WHERE purpose = 'org_structure' AND superseded_at IS NOT NULL"
        )
    )
    op.drop_constraint(FK, TABLE, type_="foreignkey")
    op.drop_column(TABLE, "superseded_reason")
    op.drop_column(TABLE, "superseded_by_id")
    op.drop_column(TABLE, "superseded_at")
