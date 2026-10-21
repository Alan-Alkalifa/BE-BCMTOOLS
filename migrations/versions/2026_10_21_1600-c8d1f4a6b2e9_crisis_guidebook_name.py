"""The crisis playbook is called the crisis guidebook

Revision ID: c8d1f4a6b2e9
Revises: a2c7e5d1f3b8
Create Date: 2026-10-21 16:00:00.000000

- Menu RA > Crisis playbook becomes Crisis guidebook at /ra/guidebook (the menu code stays
  `ra.playbook`, and /ra/playbook still opens the page).
- The ra.manage permission and the BCM Admin role say "crisis guidebook".
Only texts still at their shipped default change; an administrator's own edits are kept. The
tables (ra_playbooks, ra_playbook_steps) and the API (/api/ra/playbook) keep their names.
"""

import sqlalchemy as sa
from alembic import op

revision = "c8d1f4a6b2e9"
down_revision = "a2c7e5d1f3b8"
branch_labels = None
depends_on = None

OLD_MANAGE = (
    "Delete any RA location or assessment, approve or return on behalf of a signer, edit the"
    " crisis playbook"
)
NEW_MANAGE = (
    "Delete any RA location or assessment, approve or return on behalf of a signer, edit the"
    " crisis guidebook"
)
OLD_ADMIN = (
    "Works on every SCCA and RA: monitoring, the approval board, the settings, crises and"
    " the crisis playbook."
)
NEW_ADMIN = (
    "Works on every SCCA and RA: monitoring, the approval board, the settings, crises and"
    " the crisis guidebook."
)


def _rename(
    conn, label_from, label_to, route_from, route_to, manage_from, manage_to, admin_from, admin_to
):
    conn.execute(
        sa.text("UPDATE menus SET label = :to WHERE code = 'ra.playbook' AND label = :from"),
        {"to": label_to, "from": label_from},
    )
    conn.execute(
        sa.text("UPDATE menus SET route = :to WHERE code = 'ra.playbook' AND route = :from"),
        {"to": route_to, "from": route_from},
    )
    conn.execute(
        sa.text(
            "UPDATE permissions SET description = :to WHERE code = 'ra.manage' AND description = :from"
        ),
        {"to": manage_to, "from": manage_from},
    )
    conn.execute(
        sa.text(
            "UPDATE roles SET description = :to WHERE code = 'bcm_admin' AND description = :from"
        ),
        {"to": admin_to, "from": admin_from},
    )


def upgrade():
    _rename(
        op.get_bind(),
        "Crisis playbook",
        "Crisis guidebook",
        "/ra/playbook",
        "/ra/guidebook",
        OLD_MANAGE,
        NEW_MANAGE,
        OLD_ADMIN,
        NEW_ADMIN,
    )


def downgrade():
    _rename(
        op.get_bind(),
        "Crisis guidebook",
        "Crisis playbook",
        "/ra/guidebook",
        "/ra/playbook",
        NEW_MANAGE,
        OLD_MANAGE,
        NEW_ADMIN,
        OLD_ADMIN,
    )
