"""BIANCA email approval single-use token tracking on bianca_signoffs.

Revision ID: 9b4e2d7c1a30
Revises: f1d7b3a9c5e2
Create Date: 2026-11-27 10:15:00
"""

import sqlalchemy as sa
from alembic import op

revision = "9b4e2d7c1a30"
down_revision = "f1d7b3a9c5e2"
branch_labels = None
depends_on = None

TABLE = "bianca_signoffs"
COLUMN = "action_token_jti"


def upgrade():
    cols = {c["name"] for c in sa.inspect(op.get_bind()).get_columns(TABLE)}
    if COLUMN not in cols:
        op.add_column(TABLE, sa.Column(COLUMN, sa.String(64), nullable=True))


def downgrade():
    cols = {c["name"] for c in sa.inspect(op.get_bind()).get_columns(TABLE)}
    if COLUMN in cols:
        op.drop_column(TABLE, COLUMN)
