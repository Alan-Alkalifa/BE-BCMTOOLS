"""ra_diagrams: the recovery team structure and call tree charts, per kind

- Table ra_diagrams: a chart BCM uploaded in Administration > RA configuration > Team diagrams
  (kind, diagram, the image and who changed it). Without a row the picture of the HO workbook's
  LCP sheet is shown, so nothing is seeded.

Revision ID: e4b7c2a9d6f1
Revises: c8e2f4a7d1b9
Create Date: 2026-11-03 18:00:00.000000

MySQL commits DDL immediately, so every step checks what is already there.
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import mysql

revision = "e4b7c2a9d6f1"
down_revision = "c8e2f4a7d1b9"
branch_labels = None
depends_on = None

TABLE = "ra_diagrams"


def _tables() -> set[str]:
    return set(sa.inspect(op.get_bind()).get_table_names())


def upgrade():
    if TABLE in _tables():
        return
    op.create_table(
        TABLE,
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("diagram", sa.String(32), nullable=False),
        sa.Column("filename", sa.String(255), nullable=False),
        sa.Column("content_type", sa.String(100), nullable=False),
        sa.Column("width", sa.Integer(), nullable=False),
        sa.Column("height", sa.Integer(), nullable=False),
        sa.Column("size", sa.Integer(), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column(
            "data", sa.LargeBinary().with_variant(mysql.MEDIUMBLOB(), "mysql"), nullable=False
        ),
        sa.Column(
            "updated_by_id",
            sa.Integer(),
            sa.ForeignKey(
                "users.id", ondelete="SET NULL", name="fk_ra_diagrams_updated_by_id_users"
            ),
            nullable=True,
        ),
        sa.Column("updated_at", sa.DateTime(), server_default=sa.func.now(), nullable=True),
        sa.UniqueConstraint("kind", "diagram", name="uq_ra_diagrams_kind_diagram"),
    )


def downgrade():
    if TABLE in _tables():
        op.drop_table(TABLE)
