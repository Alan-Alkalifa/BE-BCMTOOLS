"""Merge the BIA configuration / SCCA DR head of dev/emir with DEV/PRAMA's head

d6f8a2c4e9b1 (dev/emir) joins the same two revisions as c5e8a1d4f7b3, so both are kept and
joined here: one head again.

Revision ID: f4c9b2e7a1d5
Revises: e2a7c5f9b1d4, d6f8a2c4e9b1
Create Date: 2026-11-19 11:30:00.000000
"""

revision = "f4c9b2e7a1d5"
down_revision = ("e2a7c5f9b1d4", "d6f8a2c4e9b1")
branch_labels = None
depends_on = None


def upgrade():
    pass


def downgrade():
    pass
