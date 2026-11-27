"""BIANCA: an Alternate BCM Coordinator is optional, and a BIA may have several

Revision ID: c2e8a4f6d1b3
Revises: f1d7b3a9c5e2
Create Date: 2026-11-26 14:00:00.000000
"""

import sqlalchemy as sa
from alembic import op

revision = "c2e8a4f6d1b3"
down_revision = "f1d7b3a9c5e2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    tables = set(inspector.get_table_names())
    if "bianca_alternates" in tables:
        return
    op.create_table(
        "bianca_alternates",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "assessment_id",
            sa.Integer(),
            sa.ForeignKey("bianca_assessments.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("seq", sa.Integer(), nullable=False, server_default="1"),
        sa.Column(
            "user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True
        ),
        sa.Column("name", sa.String(255), nullable=True),
        sa.Column("nik", sa.String(64), nullable=True),
        sa.Column("phone", sa.String(64), nullable=True),
        sa.Column("phone_2", sa.String(64), nullable=True),
        sa.Column("email", sa.String(255), nullable=True),
    )
    op.create_index("ix_bianca_alternates_assessment_id", "bianca_alternates", ["assessment_id"])
    if "bianca_assessments" not in tables:
        return
    # The one Alternate each BIA had becomes its first.
    op.execute(
        """
        INSERT INTO bianca_alternates
            (assessment_id, seq, user_id, name, nik, phone, phone_2, email)
        SELECT id, 1, bcm_alternate_id, bcm_alternate, bcm_alternate_nik, bcm_alternate_phone,
               bcm_alternate_phone_2, bcm_alternate_email
        FROM bianca_assessments
        WHERE bcm_alternate_id IS NOT NULL
           OR (bcm_alternate IS NOT NULL AND bcm_alternate <> '')
        """
    )


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if "bianca_alternates" in inspector.get_table_names():
        op.drop_table("bianca_alternates")
