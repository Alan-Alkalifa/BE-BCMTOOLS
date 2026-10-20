"""Monitoring for every SCCA user, scoped to their own SCCAs

- The "Monitoring" menu needs `scca.access` instead of `scca.monitor` (only if an admin has
  not changed it). Without `scca.monitor`, Monitoring shows the SCCAs the user assesses,
  contributes to or signs; with it (BCM, management), every SCCA.
- `scca.monitor` is described as "see every SCCA in Monitoring".
- Recall is removed from the approval flow; there is no data to change for it.

Revision ID: 6c2e8a4f0b91
Revises: 3b9d5f7a1c2e
Create Date: 2026-10-20 16:00:00.000000

"""

import sqlalchemy as sa
from alembic import op

revision = "6c2e8a4f0b91"
down_revision = "3b9d5f7a1c2e"
branch_labels = None
depends_on = None

OLD_TEXT = "See SCCA Monitoring: KPIs, renewals, register, bottlenecks, exports"
NEW_TEXT = "See every SCCA in Monitoring (without it, Monitoring shows only the user's own SCCAs)"


def _move_menu(conn, from_code: str, to_code: str) -> None:
    ids = dict(
        conn.execute(
            sa.text("SELECT code, id FROM permissions WHERE code IN (:a, :b)"),
            {"a": from_code, "b": to_code},
        ).all()
    )
    if from_code in ids and to_code in ids:
        conn.execute(
            sa.text(
                "UPDATE menus SET permission_id = :to WHERE code = 'scca.monitoring'"
                " AND permission_id = :from"
            ),
            {"to": ids[to_code], "from": ids[from_code]},
        )


def _describe(conn, text: str) -> None:
    conn.execute(
        sa.text("UPDATE permissions SET description = :d WHERE code = 'scca.monitor'"),
        {"d": text},
    )


def upgrade():
    conn = op.get_bind()
    _move_menu(conn, "scca.monitor", "scca.access")
    _describe(conn, NEW_TEXT)
    conn.execute(sa.text("UPDATE users SET permissions_version = permissions_version + 1"))


def downgrade():
    conn = op.get_bind()
    _move_menu(conn, "scca.access", "scca.monitor")
    _describe(conn, OLD_TEXT)
    conn.execute(sa.text("UPDATE users SET permissions_version = permissions_version + 1"))
