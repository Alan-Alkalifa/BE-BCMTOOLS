"""RA sign-off: change the signer of a waiting step and approve on the signer's behalf, as SCCA

- ra_attachments: files kept with an RA (the evidence for an approval on the signer's behalf).
- ra_signoffs.evidence_id: the evidence of the step's approval on the signer's behalf.
- ra_signoff_events: for_user_id (the signer approved for, or the signer a step was taken
  from), to_user_id (the new signer) and attachment_id (the evidence).

Revision ID: c8f4a2d6e9b1
Revises: b2f7c4e9a1d3
Create Date: 2026-10-27 14:00:00.000000

MySQL commits DDL immediately, so every step checks what is already there.
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import mysql

revision = "c8f4a2d6e9b1"
down_revision = "b2f7c4e9a1d3"
branch_labels = None
depends_on = None

ATTACHMENTS = "ra_attachments"
SIGNOFFS = "ra_signoffs"
EVENTS = "ra_signoff_events"
# table -> [(column, referenced table, ondelete, foreign key name)]
KEYS = {
    SIGNOFFS: [
        ("evidence_id", ATTACHMENTS, "SET NULL", "fk_ra_signoffs_evidence_id_ra_attachments")
    ],
    EVENTS: [
        ("for_user_id", "users", None, "fk_ra_signoff_events_for_user_id_users"),
        ("to_user_id", "users", None, "fk_ra_signoff_events_to_user_id_users"),
        (
            "attachment_id",
            ATTACHMENTS,
            "SET NULL",
            "fk_ra_signoff_events_attachment_id_ra_attachments",
        ),
    ],
}


def _inspector():
    return sa.inspect(op.get_bind())


def _columns(table: str) -> set[str]:
    return {column["name"] for column in _inspector().get_columns(table)}


def upgrade():
    if ATTACHMENTS not in _inspector().get_table_names():
        op.create_table(
            ATTACHMENTS,
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column(
                "assessment_id",
                sa.Integer(),
                sa.ForeignKey(
                    "ra_assessments.id",
                    ondelete="CASCADE",
                    name="fk_ra_attachments_assessment_id_ra_assessments",
                ),
                nullable=False,
            ),
            sa.Column("purpose", sa.String(32), nullable=False),
            sa.Column("filename", sa.String(255), nullable=False),
            sa.Column("content_type", sa.String(100), nullable=False),
            sa.Column("size", sa.Integer(), nullable=False),
            sa.Column("sha256", sa.String(64), nullable=False),
            sa.Column(
                "data", sa.LargeBinary().with_variant(mysql.MEDIUMBLOB(), "mysql"), nullable=False
            ),
            sa.Column(
                "uploaded_by_id",
                sa.Integer(),
                sa.ForeignKey("users.id", name="fk_ra_attachments_uploaded_by_id_users"),
                nullable=True,
            ),
            sa.Column("created_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
        )
    if "ix_ra_attachments_assessment_id" not in {
        index["name"] for index in _inspector().get_indexes(ATTACHMENTS)
    }:
        op.create_index("ix_ra_attachments_assessment_id", ATTACHMENTS, ["assessment_id"])

    for table, keys in KEYS.items():
        existing = _columns(table)
        for column, _target, _ondelete, _name in keys:
            if column not in existing:
                op.add_column(table, sa.Column(column, sa.Integer(), nullable=True))
        names = {fk.get("name") for fk in _inspector().get_foreign_keys(table)}
        for column, target, ondelete, name in keys:
            if name not in names:
                op.create_foreign_key(name, table, target, [column], ["id"], ondelete=ondelete)


def downgrade():
    for table, keys in KEYS.items():
        columns = {column for column, *_ in keys}
        # MySQL won't drop a column whose foreign key still exists: drop the key first.
        for fk in _inspector().get_foreign_keys(table):
            if set(fk["constrained_columns"]) & columns and fk.get("name"):
                op.drop_constraint(fk["name"], table, type_="foreignkey")
        for column in columns & _columns(table):
            op.drop_column(table, column)
    # Changed signers stay; the signer-change events go, as the older code doesn't know them.
    op.get_bind().execute(sa.text(f"DELETE FROM {EVENTS} WHERE action = 'reassigned'"))  # noqa: S608
    if ATTACHMENTS in _inspector().get_table_names():
        op.drop_table(ATTACHMENTS)
