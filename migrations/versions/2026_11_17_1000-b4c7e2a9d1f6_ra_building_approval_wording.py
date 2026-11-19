"""Rename the default building approval sign-off step.

Revision ID: b4c7e2a9d1f6
Revises: e2c8b4f1a7d3
Create Date: 2026-11-17 10:00:00.000000
"""

import json

import sqlalchemy as sa
from alembic import op

revision = "b4c7e2a9d1f6"
down_revision = "e2c8b4f1a7d3"
branch_labels = None
depends_on = None

OLD_LABEL = "Building approved by Building Approver"
NEW_LABEL = "Building Approved by BCM Administrator"


def _reword(old_label: str, new_label: str) -> None:
    if "ra_formula_versions" not in set(sa.inspect(op.get_bind()).get_table_names()):
        return
    conn = op.get_bind()
    rows = conn.execute(
        sa.text(
            "SELECT id, signoff_steps FROM ra_formula_versions"
            " WHERE signoff_steps IS NOT NULL"
        )
    ).all()
    for version_id, raw in rows:
        steps = json.loads(raw) if isinstance(raw, (str, bytes)) else raw
        if not isinstance(steps, list):
            continue
        changed = [
            {
                **step,
                "label": new_label,
            }
            if (
                isinstance(step, dict)
                and step.get("code") == "building_approval"
                and step.get("label") == old_label
                and step.get("title") == "Building Approver"
            )
            else step
            for step in steps
        ]
        if changed != steps:
            conn.execute(
                sa.text("UPDATE ra_formula_versions SET signoff_steps = :s WHERE id = :i"),
                {"s": json.dumps(changed), "i": version_id},
            )


def upgrade():
    _reword(OLD_LABEL, NEW_LABEL)


def downgrade():
    _reword(NEW_LABEL, OLD_LABEL)
