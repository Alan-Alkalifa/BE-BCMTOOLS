"""add ra sign-off workflow: assessment status, assigned signers, approvals and history

Revision ID: b7d2e94c1a35
Revises: 3fa9b6e0c172
Create Date: 2026-10-20 09:00:00.000000

Sign-offs become an approval flow: each role gets a BCM Tools user (signer_id) who approves in
turn. Existing assessments start as drafts; their names and dates stay as they were.

MySQL commits DDL immediately, so every step checks what is already there and the migration can
be run again after a failed run.
"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = 'b7d2e94c1a35'
down_revision = '3fa9b6e0c172'
branch_labels = None
depends_on = None

STATUS_INDEX = "ix_ra_assessments_status"
EVENTS_INDEX = "ix_ra_signoff_events_assessment_id"

ASSESSMENT_COLUMNS = (
    ("status", lambda: sa.Column(
        "status", sa.String(length=16), nullable=False, server_default="draft"
    )),
    ("current_signoff_role", lambda: sa.Column(
        "current_signoff_role", sa.String(length=32), nullable=True
    )),
    ("submitted_at", lambda: sa.Column("submitted_at", sa.DateTime(), nullable=True)),
    ("submitted_by_id", lambda: sa.Column(
        "submitted_by_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=True
    )),
    ("approved_at", lambda: sa.Column("approved_at", sa.DateTime(), nullable=True)),
    ("returned_at", lambda: sa.Column("returned_at", sa.DateTime(), nullable=True)),
    ("returned_by_id", lambda: sa.Column(
        "returned_by_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=True
    )),
    ("returned_comment", lambda: sa.Column("returned_comment", sa.Text(), nullable=True)),
)
SIGNOFF_COLUMNS = (
    ("signer_id", lambda: sa.Column(
        "signer_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=True
    )),
    ("approved_at", lambda: sa.Column("approved_at", sa.DateTime(), nullable=True)),
    ("approved_by_id", lambda: sa.Column(
        "approved_by_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=True
    )),
    ("comment", lambda: sa.Column("comment", sa.Text(), nullable=True)),
)


def _inspector():
    return sa.inspect(op.get_bind())


def _columns(table: str) -> set[str]:
    return {column["name"] for column in _inspector().get_columns(table)}


def _add_columns(table: str, columns) -> None:
    existing = _columns(table)
    for name, make in columns:
        if name not in existing:
            op.add_column(table, make())


def upgrade():
    _add_columns("ra_assessments", ASSESSMENT_COLUMNS)
    _add_columns("ra_signoffs", SIGNOFF_COLUMNS)
    if STATUS_INDEX not in {i["name"] for i in _inspector().get_indexes("ra_assessments")}:
        op.create_index(STATUS_INDEX, "ra_assessments", ["status"], unique=False)

    if "ra_signoff_events" not in _inspector().get_table_names():
        op.create_table(
            "ra_signoff_events",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("assessment_id", sa.Integer(), nullable=False),
            sa.Column("action", sa.String(length=16), nullable=False),
            sa.Column("role", sa.String(length=32), nullable=True),
            sa.Column("user_id", sa.Integer(), nullable=True),
            sa.Column("comment", sa.Text(), nullable=True),
            sa.Column("created_at", sa.DateTime(), server_default=sa.text("now()"), nullable=False),
            sa.ForeignKeyConstraint(["assessment_id"], ["ra_assessments.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["user_id"], ["users.id"]),
            sa.PrimaryKeyConstraint("id"),
        )
        op.create_index(EVENTS_INDEX, "ra_signoff_events", ["assessment_id"], unique=False)


def _drop_columns(table: str, names) -> None:
    # MySQL won't drop a column whose foreign key still exists: drop the key first.
    inspector = _inspector()
    existing = _columns(table)
    for fk in inspector.get_foreign_keys(table):
        if set(fk["constrained_columns"]) & set(names) and fk.get("name"):
            op.drop_constraint(fk["name"], table, type_="foreignkey")
    for name in names:
        if name in existing:
            op.drop_column(table, name)


def downgrade():
    if "ra_signoff_events" in _inspector().get_table_names():
        op.drop_table("ra_signoff_events")
    if STATUS_INDEX in {i["name"] for i in _inspector().get_indexes("ra_assessments")}:
        op.drop_index(STATUS_INDEX, table_name="ra_assessments")
    _drop_columns("ra_signoffs", [name for name, _ in SIGNOFF_COLUMNS])
    _drop_columns("ra_assessments", [name for name, _ in ASSESSMENT_COLUMNS])
