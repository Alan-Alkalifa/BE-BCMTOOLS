"""Media Cloud: the moment before which no request is sent after HTTP 429

- ra_settings.mediacloud_wait_until: set from the 429 answer (at least 15 minutes, or the
  Retry-After Media Cloud sends); the scheduled read and the run skip until then.

Revision ID: d4f6a8c0e2b3
Revises: c3e5a7b9d1f2
Create Date: 2026-12-07 10:00:00.000000

MySQL commits DDL immediately, so the step checks what is already there.
"""

import sqlalchemy as sa
from alembic import op

revision = "d4f6a8c0e2b3"
down_revision = "c3e5a7b9d1f2"
branch_labels = None
depends_on = None

SETTINGS = "ra_settings"
COLUMN = "mediacloud_wait_until"


def _columns() -> set[str]:
    return {column["name"] for column in sa.inspect(op.get_bind()).get_columns(SETTINGS)}


def upgrade():
    if COLUMN not in _columns():
        op.add_column(SETTINGS, sa.Column(COLUMN, sa.DateTime(), nullable=True))


def downgrade():
    if COLUMN in _columns():
        op.drop_column(SETTINGS, COLUMN)
