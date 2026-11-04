"""Task Management for everyone

Task Management now covers every module: each user sees what waits for them, BCM also every
waiting, stuck and overdue item. Its menu needs `scca.access` instead of `ra.location.approve`,
and RA or RA Branch access opens it too (rbac.SHARED_MENU_GROUPS). A permission an admin chose
for it is kept.

Revision ID: e8b4d2f6a9c1
Revises: d1a7c3e9f5b2
Create Date: 2026-10-30 15:00:00.000000
"""

import sqlalchemy as sa
from alembic import op

revision = "e8b4d2f6a9c1"
down_revision = "d1a7c3e9f5b2"
branch_labels = None
depends_on = None

PERMISSION = "SELECT id FROM permissions WHERE code = :code"
UPDATE = "UPDATE menus SET permission_id = :to WHERE code = 'tasks' AND permission_id = :was"


def _move(source: str, target: str) -> None:
    conn = op.get_bind()
    if "menus" not in sa.inspect(conn).get_table_names():
        return
    was = conn.execute(sa.text(PERMISSION), {"code": source}).scalar()
    to = conn.execute(sa.text(PERMISSION), {"code": target}).scalar()
    if was and to:
        conn.execute(sa.text(UPDATE), {"to": to, "was": was})


def upgrade():
    _move("ra.location.approve", "scca.access")


def downgrade():
    _move("scca.access", "ra.location.approve")
