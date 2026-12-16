"""Merge DEV-BCMTOOLS and Shared BIA migrations

Revision ID: c864190cee38
Revises: f1a2b3c4d5e6, bd779ff0e493
Create Date: 2026-12-14 06:25:28.020815

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = 'c864190cee38'
down_revision = ('f1a2b3c4d5e6', 'bd779ff0e493')
branch_labels = None
depends_on = None


def upgrade():
    pass


def downgrade():
    pass
