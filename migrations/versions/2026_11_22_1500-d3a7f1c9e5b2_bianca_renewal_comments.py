"""BIANCA: a draft knows the final BIA it renews; review comments on each tab

Revision ID: d3a7f1c9e5b2
Revises: b8f319c4a672
Create Date: 2026-11-22 15:00:00.000000
"""

import sqlalchemy as sa
from alembic import op

revision = "d3a7f1c9e5b2"
down_revision = "b8f319c4a672"
branch_labels = None
depends_on = None


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    tables = set(inspector.get_table_names())
    if "bianca_assessments" in tables:
        columns = {c["name"] for c in inspector.get_columns("bianca_assessments")}
        if "renewal_of_id" not in columns:
            with op.batch_alter_table("bianca_assessments") as batch:
                batch.add_column(sa.Column("renewal_of_id", sa.Integer(), nullable=True))
                batch.create_index("ix_bianca_assessments_renewal_of_id", ["renewal_of_id"])
                batch.create_foreign_key(
                    "fk_bianca_assessments_renewal_of",
                    "bianca_assessments",
                    ["renewal_of_id"],
                    ["id"],
                    ondelete="SET NULL",
                )
    if "bianca_comments" not in tables:
        op.create_table(
            "bianca_comments",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column(
                "assessment_id",
                sa.Integer(),
                sa.ForeignKey("bianca_assessments.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("tab", sa.String(16), nullable=False),
            sa.Column("role", sa.String(40), nullable=True),
            sa.Column("author_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
            sa.Column("body", sa.Text(), nullable=False),
            sa.Column("created_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
        )
        op.create_index("ix_bianca_comments_assessment_id", "bianca_comments", ["assessment_id"])


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if "bianca_comments" in inspector.get_table_names():
        op.drop_table("bianca_comments")
    columns = {c["name"] for c in inspector.get_columns("bianca_assessments")}
    if "renewal_of_id" in columns:
        with op.batch_alter_table("bianca_assessments") as batch:
            batch.drop_constraint("fk_bianca_assessments_renewal_of", type_="foreignkey")
            batch.drop_index("ix_bianca_assessments_renewal_of_id")
            batch.drop_column("renewal_of_id")
