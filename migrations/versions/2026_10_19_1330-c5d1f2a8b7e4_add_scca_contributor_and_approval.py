"""add scca contributor, sign-off users, approval flow and comments

Revision ID: c5d1f2a8b7e4
Revises: a4c8e2b91d10
Create Date: 2026-10-19 13:30:00.000000

"""

import sqlalchemy as sa
from alembic import op

revision = "c5d1f2a8b7e4"
down_revision = "a4c8e2b91d10"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "scca_assessments",
        sa.Column("status", sa.String(length=20), nullable=False, server_default="draft"),
    )
    op.add_column("scca_assessments", sa.Column("pending_role", sa.String(length=40), nullable=True))
    op.add_column("scca_assessments", sa.Column("submitted_at", sa.DateTime(), nullable=True))
    op.add_column("scca_assessments", sa.Column("finalised_at", sa.DateTime(), nullable=True))
    op.add_column("scca_assessments", sa.Column("contributor_id", sa.Integer(), nullable=True))
    op.create_foreign_key(
        "fk_scca_assessments_contributor_id_users",
        "scca_assessments",
        "users",
        ["contributor_id"],
        ["id"],
    )
    op.create_index("ix_scca_assessments_status", "scca_assessments", ["status"])

    op.add_column("scca_signoffs", sa.Column("user_id", sa.Integer(), nullable=True))
    op.add_column("scca_signoffs", sa.Column("status", sa.String(length=10), nullable=True))
    op.add_column("scca_signoffs", sa.Column("decided_at", sa.DateTime(), nullable=True))
    op.add_column("scca_signoffs", sa.Column("decision_note", sa.Text(), nullable=True))
    op.create_foreign_key(
        "fk_scca_signoffs_user_id_users", "scca_signoffs", "users", ["user_id"], ["id"]
    )
    op.create_index("ix_scca_signoffs_user_id", "scca_signoffs", ["user_id"])

    op.create_table(
        "scca_comments",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("assessment_id", sa.Integer(), nullable=False),
        sa.Column("tab", sa.String(length=20), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("author_id", sa.Integer(), nullable=True),
        sa.Column("author_role", sa.String(length=40), nullable=True),
        sa.Column("created_at", sa.DateTime(), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["assessment_id"], ["scca_assessments.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["author_id"], ["users.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_scca_comments_assessment_id", "scca_comments", ["assessment_id"])

    op.create_table(
        "scca_approval_events",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("assessment_id", sa.Integer(), nullable=False),
        sa.Column("action", sa.String(length=12), nullable=False),
        sa.Column("role", sa.String(length=40), nullable=True),
        sa.Column("actor_id", sa.Integer(), nullable=True),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["assessment_id"], ["scca_assessments.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["actor_id"], ["users.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_scca_approval_events_assessment_id", "scca_approval_events", ["assessment_id"]
    )


def downgrade():
    op.drop_index("ix_scca_approval_events_assessment_id", table_name="scca_approval_events")
    op.drop_table("scca_approval_events")
    op.drop_index("ix_scca_comments_assessment_id", table_name="scca_comments")
    op.drop_table("scca_comments")

    op.drop_index("ix_scca_signoffs_user_id", table_name="scca_signoffs")
    op.drop_constraint("fk_scca_signoffs_user_id_users", "scca_signoffs", type_="foreignkey")
    op.drop_column("scca_signoffs", "decision_note")
    op.drop_column("scca_signoffs", "decided_at")
    op.drop_column("scca_signoffs", "status")
    op.drop_column("scca_signoffs", "user_id")

    op.drop_index("ix_scca_assessments_status", table_name="scca_assessments")
    op.drop_constraint(
        "fk_scca_assessments_contributor_id_users", "scca_assessments", type_="foreignkey"
    )
    op.drop_column("scca_assessments", "contributor_id")
    op.drop_column("scca_assessments", "finalised_at")
    op.drop_column("scca_assessments", "submitted_at")
    op.drop_column("scca_assessments", "pending_role")
    op.drop_column("scca_assessments", "status")
