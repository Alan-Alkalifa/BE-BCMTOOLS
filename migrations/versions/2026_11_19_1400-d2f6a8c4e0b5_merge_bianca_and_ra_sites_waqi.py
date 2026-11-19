"""Merge the BIANCA head and the RA Sites, migration, weather and WAQI head

Both branches were developed in parallel, so Alembic saw two heads. Nothing to migrate.

Revision ID: d2f6a8c4e0b5
Revises: c5e8a1d4f7b3, b9e1d5a3c7f4
Create Date: 2026-11-19 14:00:00.000000
"""

revision = "d2f6a8c4e0b5"
down_revision = ("c5e8a1d4f7b3", "b9e1d5a3c7f4")
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
