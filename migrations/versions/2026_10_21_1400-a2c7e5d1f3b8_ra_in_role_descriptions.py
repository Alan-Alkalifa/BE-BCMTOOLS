"""Mention RA in the default roles' descriptions

Revision ID: a2c7e5d1f3b8
Revises: 8f3c2d6e1a94
Create Date: 2026-10-21 14:00:00.000000

Only descriptions still at a shipped default change; an administrator's own text is kept.
"""

import sqlalchemy as sa
from alembic import op

revision = "a2c7e5d1f3b8"
down_revision = "8f3c2d6e1a94"
branch_labels = None
depends_on = None

# role code: (earlier defaults, new description)
DESCRIPTIONS = {
    "bcm_admin": (
        (
            "Works on every SCCA.",
            "Works on every SCCA: monitoring, the approval board and the SCCA settings.",
        ),
        "Works on every SCCA and RA: monitoring, the approval board, the settings, crises and"
        " the crisis playbook.",
    ),
    "bcm_management": (
        ("Watches every SCCA in Monitoring and opens them read-only; does not edit or approve.",),
        "Watches every SCCA in Monitoring and opens SCCAs and RAs read-only; declares and closes"
        " crises.",
    ),
    "bcm_user": (
        ("Creates SCCAs and works on the ones they take part in.",),
        "Creates SCCAs and RAs and works on the ones they take part in.",
    ),
    "viewer": (
        ("Opens the SCCAs they sign off; cannot create.",),
        "Opens the SCCAs and RAs they sign off; cannot create.",
    ),
}


def _set(conn, code, old_values, new):
    for old in old_values:
        conn.execute(
            sa.text("UPDATE roles SET description = :n WHERE code = :c AND description = :o"),
            {"n": new, "c": code, "o": old},
        )


def upgrade():
    conn = op.get_bind()
    for code, (old_values, new) in DESCRIPTIONS.items():
        _set(conn, code, old_values, new)


def downgrade():
    conn = op.get_bind()
    for code, (old_values, new) in DESCRIPTIONS.items():
        _set(conn, code, (new,), old_values[-1])
