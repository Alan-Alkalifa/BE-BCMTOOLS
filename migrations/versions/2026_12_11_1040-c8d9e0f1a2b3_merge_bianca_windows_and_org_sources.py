"""merge BIA windows head and organization sources / function master head

b2c3d4e5f6a7 (DEV/CLAUDIO: BIA assessment windows and org tracking) and 217570a0aaae
(DEV-BCMTOOLS: organization source data, unit check, and master business functions) touch
different tables, so this merge joins them into a single Alembic head.

Revision ID: c8d9e0f1a2b3
Revises: b2c3d4e5f6a7, 217570a0aaae
Create Date: 2026-12-11 10:40:00.000000

"""

# revision identifiers, used by Alembic.
revision = "c8d9e0f1a2b3"
down_revision = ("b2c3d4e5f6a7", "217570a0aaae")
branch_labels = None
depends_on = None


def upgrade():
    pass


def downgrade():
    pass
