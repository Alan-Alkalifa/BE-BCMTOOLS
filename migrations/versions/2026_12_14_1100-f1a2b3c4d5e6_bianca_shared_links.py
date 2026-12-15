"""Cancelled & Shared BIA links and approval sign-off tables.

Revision ID: f1a2b3c4d5e6
Revises: e3a7c1d9f2b4
Create Date: 2026-12-14 11:00:00
"""

import sqlalchemy as sa
from alembic import op

revision = "f1a2b3c4d5e6"
down_revision = "e3a7c1d9f2b4"
branch_labels = None
depends_on = None


def _tables() -> set[str]:
    return set(sa.inspect(op.get_bind()).get_table_names())


def _columns(table: str) -> set[str]:
    return {col["name"] for col in sa.inspect(op.get_bind()).get_columns(table)}


def _indexes(table: str) -> set[str]:
    return {ix["name"] for ix in sa.inspect(op.get_bind()).get_indexes(table)}


def _fks(table: str) -> set[str]:
    return {fk["name"] for fk in sa.inspect(op.get_bind()).get_foreign_keys(table) if fk.get("name")}


def upgrade() -> None:
    cols = _columns("bianca_assessments")
    with op.batch_alter_table("bianca_assessments") as batch:
        if "cancel_reason" not in cols:
            batch.add_column(sa.Column("cancel_reason", sa.Text(), nullable=True))
        if "cancelled_at" not in cols:
            batch.add_column(sa.Column("cancelled_at", sa.DateTime(), nullable=True))
        if "cancelled_by_id" not in cols:
            batch.add_column(sa.Column("cancelled_by_id", sa.Integer(), nullable=True))
    if "fk_bianca_assessments_cancelled_by_id" not in _fks("bianca_assessments"):
        op.create_foreign_key(
            "fk_bianca_assessments_cancelled_by_id",
            "bianca_assessments",
            "users",
            ["cancelled_by_id"],
            ["id"],
            ondelete="SET NULL",
        )

    tables = _tables()
    if "bianca_shared_links" not in tables:
        op.create_table(
            "bianca_shared_links",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column(
                "source_assessment_id",
                sa.Integer(),
                sa.ForeignKey("bianca_assessments.id", ondelete="CASCADE"),
                nullable=False,
                unique=True,
            ),
            sa.Column("source_prior_status", sa.String(20), nullable=False),
            sa.Column("source_directorate", sa.String(255)),
            sa.Column("source_sub_directorate", sa.String(255)),
            sa.Column("source_org_group", sa.String(255)),
            sa.Column(
                "target_assessment_id",
                sa.Integer(),
                sa.ForeignKey("bianca_assessments.id", ondelete="SET NULL"),
            ),
            sa.Column(
                "status",
                sa.String(24),
                nullable=False,
                server_default="pending_decision",
            ),
            sa.Column("cancel_reason", sa.Text()),
            sa.Column(
                "cancelled_by_id",
                sa.Integer(),
                sa.ForeignKey("users.id", ondelete="SET NULL"),
            ),
            sa.Column("cancelled_at", sa.DateTime()),
            sa.Column("share_note", sa.Text()),
            sa.Column("decision_note", sa.Text()),
            sa.Column("pending_step_seq", sa.Integer()),
            sa.Column(
                "submitted_by_id",
                sa.Integer(),
                sa.ForeignKey("users.id", ondelete="SET NULL"),
            ),
            sa.Column("submitted_at", sa.DateTime()),
            sa.Column("approved_at", sa.DateTime()),
            sa.Column("created_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
        )
    for col in (
        "source_assessment_id",
        "source_directorate",
        "source_sub_directorate",
        "source_org_group",
        "target_assessment_id",
        "status",
    ):
        ix = f"ix_bianca_shared_links_{col}"
        if ix not in _indexes("bianca_shared_links"):
            op.create_index(ix, "bianca_shared_links", [col])

    if "bianca_shared_signoffs" not in tables:
        op.create_table(
            "bianca_shared_signoffs",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column(
                "link_id",
                sa.Integer(),
                sa.ForeignKey("bianca_shared_links.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("seq", sa.Integer(), nullable=False),
            sa.Column("side", sa.String(16), nullable=False),
            sa.Column("role", sa.String(40), nullable=False),
            sa.Column("title", sa.String(255), nullable=False),
            sa.Column(
                "user_id",
                sa.Integer(),
                sa.ForeignKey("users.id", ondelete="SET NULL"),
            ),
            sa.Column("name", sa.String(255)),
            sa.Column("designation", sa.String(255)),
            sa.Column("status", sa.String(16), nullable=False, server_default="pending"),
            sa.Column("decided_at", sa.DateTime()),
            sa.Column("decision_note", sa.Text()),
            sa.Column("pending_since", sa.DateTime()),
            sa.Column(
                "decided_by_id",
                sa.Integer(),
                sa.ForeignKey("users.id", ondelete="SET NULL"),
            ),
        )
    for col in ("link_id", "user_id"):
        ix = f"ix_bianca_shared_signoffs_{col}"
        if ix not in _indexes("bianca_shared_signoffs"):
            op.create_index(ix, "bianca_shared_signoffs", [col])


def downgrade() -> None:
    tables = _tables()
    if "bianca_shared_signoffs" in tables:
        op.drop_table("bianca_shared_signoffs")
    if "bianca_shared_links" in tables:
        op.drop_table("bianca_shared_links")
    if "fk_bianca_assessments_cancelled_by_id" in _fks("bianca_assessments"):
        op.drop_constraint(
            "fk_bianca_assessments_cancelled_by_id", "bianca_assessments", type_="foreignkey"
        )
    cols = _columns("bianca_assessments")
    with op.batch_alter_table("bianca_assessments") as batch:
        for col in ("cancelled_by_id", "cancelled_at", "cancel_reason"):
            if col in cols:
                batch.drop_column(col)
