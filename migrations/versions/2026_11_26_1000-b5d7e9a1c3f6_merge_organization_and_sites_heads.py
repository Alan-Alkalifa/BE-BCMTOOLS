"""Merge the two lines of migrations

- d4f6b8c0e1a3 (Master data > Organization structure: BCM Admin keeps it, DEV/EMIR) and
  a7e3c9f1d5b2 (the merge of Master MTD and the Sites map, DEV-BCMTOOLS) both followed
  f1d7b3a9c5e2, so the history had two heads. This revision joins them; it changes nothing.

Revision ID: b5d7e9a1c3f6
Revises: d4f6b8c0e1a3, a7e3c9f1d5b2
Create Date: 2026-11-26 10:00:00
"""

revision = "b5d7e9a1c3f6"
down_revision = ("d4f6b8c0e1a3", "a7e3c9f1d5b2")
branch_labels = None
depends_on = None


def upgrade():
    pass


def downgrade():
    pass
