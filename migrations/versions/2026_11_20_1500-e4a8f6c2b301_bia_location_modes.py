"""Store BIA-only office location types alongside optional building references."""

import sqlalchemy as sa
from alembic import op

revision = "e4a8f6c2b301"
down_revision = "c9e4a7b3f102"
branch_labels = None
depends_on = None


def upgrade():
    for field in ("main_location_mode", "alt_location_mode"):
        op.add_column("bianca_assessments", sa.Column(field, sa.String(16)))


def downgrade():
    for field in ("alt_location_mode", "main_location_mode"):
        op.drop_column("bianca_assessments", field)
