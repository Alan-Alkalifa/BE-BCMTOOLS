"""Merge the BIANCA head and the BMKG alert radius head.

The merged application uses the Master data group. Keep its existing menus and grants when
this revision is applied, including when upgrading a database already on the Master data branch.

Revision ID: f2b8d4a6c9e1
Revises: e7b2c4f9a1d3, e8a2c6f0b4d9
Create Date: 2026-11-20 15:00:00.000000
"""

revision = "f2b8d4a6c9e1"
down_revision = ("e7b2c4f9a1d3", "e8a2c6f0b4d9")
branch_labels = None
depends_on = None

def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
