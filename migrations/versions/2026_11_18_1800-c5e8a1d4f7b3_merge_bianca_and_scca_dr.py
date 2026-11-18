"""Merge the BIA configuration and the SCCA DR decision heads

Both branches were developed in parallel, so Alembic saw two heads. Nothing to migrate.

Revision ID: c5e8a1d4f7b3
Revises: b7d2e8f4a6c1, a9d3c7e5f2b4
Create Date: 2026-11-18 18:00:00.000000
"""

revision = "c5e8a1d4f7b3"
down_revision = ("b7d2e8f4a6c1", "a9d3c7e5f2b4")
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
