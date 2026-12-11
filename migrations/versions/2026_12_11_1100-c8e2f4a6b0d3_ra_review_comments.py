"""RA review comments, as SCCA's: `ra_comments` (a comment on one tab of an RA in approval) and
the live *Comments on every tab* per sign-off step, `ra_step_signers.comments_all_tabs` (None
follows the step's flag in the RA's configuration version, which lives in the version's
`signoff_steps` JSON and needs no column).

Expand only and idempotent: the table, its index and the column are created when missing.

Revision ID: c8e2f4a6b0d3
Revises: b7ef19206c5d
Create Date: 2026-12-11 11:00:00
"""

import sqlalchemy as sa
from alembic import op

revision = "c8e2f4a6b0d3"
down_revision = "b7ef19206c5d"
branch_labels = None
depends_on = None

INDEX = "ix_ra_comments_assessment_id"


def upgrade():
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    if "ra_comments" not in set(inspector.get_table_names()):
        op.create_table(
            "ra_comments",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("assessment_id", sa.Integer(), nullable=False),
            sa.Column("tab", sa.String(length=20), nullable=False),
            sa.Column("body", sa.Text(), nullable=False),
            sa.Column("author_id", sa.Integer(), nullable=True),
            sa.Column("author_role", sa.String(length=40), nullable=True),
            sa.Column("created_at", sa.DateTime(), server_default=sa.text("now()"), nullable=False),
            sa.ForeignKeyConstraint(
                ["assessment_id"],
                ["ra_assessments.id"],
                name="fk_ra_comments_assessment_id",
                ondelete="CASCADE",
            ),
            sa.ForeignKeyConstraint(["author_id"], ["users.id"], name="fk_ra_comments_author_id"),
            sa.PrimaryKeyConstraint("id"),
        )
    if INDEX not in {ix["name"] for ix in sa.inspect(conn).get_indexes("ra_comments")}:
        op.create_index(INDEX, "ra_comments", ["assessment_id"])

    columns = {column["name"] for column in sa.inspect(conn).get_columns("ra_step_signers")}
    if "comments_all_tabs" not in columns:
        op.add_column("ra_step_signers", sa.Column("comments_all_tabs", sa.Boolean(), nullable=True))


def downgrade():
    conn = op.get_bind()
    columns = {column["name"] for column in sa.inspect(conn).get_columns("ra_step_signers")}
    if "comments_all_tabs" in columns:
        op.drop_column("ra_step_signers", "comments_all_tabs")
    if "ra_comments" in set(sa.inspect(conn).get_table_names()):
        op.drop_table("ra_comments")
