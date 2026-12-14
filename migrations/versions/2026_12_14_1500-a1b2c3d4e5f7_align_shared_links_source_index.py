"""Align bianca_shared_links.source_assessment_id index with SQLAlchemy model

Revision ID: a1b2c3d4e5f7
Revises: d9a1b2c3e4f5
Create Date: 2026-12-14 15:00:00.000000

"""

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = "a1b2c3d4e5f7"
down_revision = "d9a1b2c3e4f5"
branch_labels = None
depends_on = None


def _indexes(table: str) -> dict[str, dict]:
    return {ix["name"]: ix for ix in sa.inspect(op.get_bind()).get_indexes(table) if ix.get("name")}


def upgrade() -> None:
    ixs = _indexes("bianca_shared_links")
    ix_name = "ix_bianca_shared_links_source_assessment_id"
    if ix_name in ixs and not ixs[ix_name].get("unique"):
        op.drop_index(ix_name, table_name="bianca_shared_links")
        ixs = _indexes("bianca_shared_links")
    if ix_name not in ixs:
        op.create_index(ix_name, "bianca_shared_links", ["source_assessment_id"], unique=True)
        ixs = _indexes("bianca_shared_links")
    if "source_assessment_id" in ixs:
        op.drop_index("source_assessment_id", table_name="bianca_shared_links")


def downgrade() -> None:
    ixs = _indexes("bianca_shared_links")
    ix_name = "ix_bianca_shared_links_source_assessment_id"
    if "source_assessment_id" not in ixs:
        op.create_index(
            "source_assessment_id", "bianca_shared_links", ["source_assessment_id"], unique=True
        )
    if ix_name in ixs and ixs[ix_name].get("unique"):
        op.drop_index(ix_name, table_name="bianca_shared_links")
        op.create_index(ix_name, "bianca_shared_links", ["source_assessment_id"], unique=False)
