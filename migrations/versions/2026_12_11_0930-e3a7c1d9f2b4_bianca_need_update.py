"""BIA Need Update columns on bianca_assessments.

Revision ID: e3a7c1d9f2b4
Revises: c8d9e0f1a2b3
Create Date: 2026-12-11 09:30:00
"""

import sqlalchemy as sa
from alembic import op

revision = "e3a7c1d9f2b4"
down_revision = "c8d9e0f1a2b3"
branch_labels = None
depends_on = None


def upgrade():
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    existing = {col["name"] for col in inspector.get_columns("bianca_assessments")}
    with op.batch_alter_table("bianca_assessments") as batch:
        if "needs_update" not in existing:
            batch.add_column(
                sa.Column(
                    "needs_update",
                    sa.Boolean(),
                    nullable=False,
                    server_default=sa.text("0"),
                )
            )
            batch.create_index("ix_bianca_assessments_needs_update", ["needs_update"])
        if "needs_update_reason" not in existing:
            batch.add_column(sa.Column("needs_update_reason", sa.Text(), nullable=True))
        if "needs_update_at" not in existing:
            batch.add_column(sa.Column("needs_update_at", sa.DateTime(), nullable=True))
        if "needs_update_change_id" not in existing:
            batch.add_column(sa.Column("needs_update_change_id", sa.Integer(), nullable=True))
            batch.create_foreign_key(
                "fk_bianca_assessments_needs_update_change_id",
                "bianca_organization_changes",
                ["needs_update_change_id"],
                ["id"],
                ondelete="SET NULL",
            )


def downgrade():
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    existing = {col["name"] for col in inspector.get_columns("bianca_assessments")}
    with op.batch_alter_table("bianca_assessments") as batch:
        if "needs_update_change_id" in existing:
            batch.drop_constraint(
                "fk_bianca_assessments_needs_update_change_id", type_="foreignkey"
            )
            batch.drop_column("needs_update_change_id")
        if "needs_update_at" in existing:
            batch.drop_column("needs_update_at")
        if "needs_update_reason" in existing:
            batch.drop_column("needs_update_reason")
        if "needs_update" in existing:
            batch.drop_index("ix_bianca_assessments_needs_update")
            batch.drop_column("needs_update")
