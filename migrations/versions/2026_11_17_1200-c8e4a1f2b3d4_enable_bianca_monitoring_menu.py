"""Re-enable the BIANCA > Monitoring menu now that Monitoring is present.

Also removes any legacy `/admin/bia-config` placeholder entry if present, since
Administration > BIA configuration is registered under `/admin/bianca-config`.

Revision ID: c8e4a1f2b3d4
Revises: b7d2e8f4a6c1
Create Date: 2026-11-17 12:00:00.000000
"""

import sqlalchemy as sa
from alembic import op

revision = "c8e4a1f2b3d4"
down_revision = "b7d2e8f4a6c1"
branch_labels = None
depends_on = None


def upgrade():
    conn = op.get_bind()
    conn.execute(
        sa.text(
            "UPDATE menus SET is_active=1 "
            "WHERE code='bianca.monitoring' AND route='/bianca/monitoring'"
        )
    )
    conn.execute(
        sa.text("DELETE FROM menus WHERE code='admin.bia_config' AND route='/admin/bia-config'")
    )


def downgrade():
    conn = op.get_bind()
    conn.execute(
        sa.text(
            "UPDATE menus SET is_active=0 "
            "WHERE code='bianca.monitoring' AND route='/bianca/monitoring'"
        )
    )
