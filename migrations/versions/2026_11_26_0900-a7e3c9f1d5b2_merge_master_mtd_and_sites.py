"""Merge the two lines of migrations

- f1d7b3a9c5e2 (Master data > Master MTD, from DEV-BCMTOOLS) and c4a8e2f6b0d3 (the building map
  at /sites/map, from DEV/LIGAT) both followed earlier revisions on their own branches, so the
  history had two heads. This revision joins them; it changes nothing.

Revision ID: a7e3c9f1d5b2
Revises: f1d7b3a9c5e2, c4a8e2f6b0d3
Create Date: 2026-11-26 09:00:00
"""

revision = "a7e3c9f1d5b2"
down_revision = ("f1d7b3a9c5e2", "c4a8e2f6b0d3")
branch_labels = None
depends_on = None


def upgrade():
    pass


def downgrade():
    pass
