"""Merge the BIANCA head and the RA version codes head

Both branches were developed in parallel, so Alembic saw two heads. Nothing to migrate.

Revision ID: a4e7c2f9b6d1
Revises: 5a08e6158f70, f9b3d7a1c5e2
Create Date: 2026-11-23 11:00:00.000000
"""

revision = "a4e7c2f9b6d1"
down_revision = ("5a08e6158f70", "f9b3d7a1c5e2")
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
