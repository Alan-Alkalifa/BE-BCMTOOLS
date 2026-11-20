"""merge bianca attachments and master organization heads

Revision ID: fead4eca90e0
Revises: c8f2a5d1e7b4, b6a2f7e4c901
Create Date: 2026-11-20 07:15:10.103344

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = 'fead4eca90e0'
down_revision = ('c8f2a5d1e7b4', 'b6a2f7e4c901')
branch_labels = None
depends_on = None


def upgrade():
    pass


def downgrade():
    pass
