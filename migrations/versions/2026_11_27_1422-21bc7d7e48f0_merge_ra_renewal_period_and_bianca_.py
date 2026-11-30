"""merge RA renewal period and Bianca alternates

Revision ID: 21bc7d7e48f0
Revises: c2e8a4f6d1b3, c7d2a4f8e1b6
Create Date: 2026-11-27 14:22:45.935949

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = '21bc7d7e48f0'
down_revision = ('c2e8a4f6d1b3', 'c7d2a4f8e1b6')
branch_labels = None
depends_on = None


def upgrade():
    pass


def downgrade():
    pass
