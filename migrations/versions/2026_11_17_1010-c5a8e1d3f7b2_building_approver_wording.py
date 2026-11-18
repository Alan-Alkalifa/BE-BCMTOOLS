"""Rename the default building approval step.

Revision ID: c5a8e1d3f7b2
Revises: e2c8b4f1a7d3
Create Date: 2026-11-17 10:10:00.000000
"""

import json

import sqlalchemy as sa
from alembic import op

revision = "c5a8e1d3f7b2"
down_revision = "e2c8b4f1a7d3"
branch_labels = None
depends_on = None

OLD_LABEL = "Building approved by Building Approver"
NEW_LABEL = "Building approved by BCM Administrator"


def _steps(forward: bool) -> None:
    if "ra_formula_versions" not in set(sa.inspect(op.get_bind()).get_table_names()):
        return

    before, after = (OLD_LABEL, NEW_LABEL) if forward else (NEW_LABEL, OLD_LABEL)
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
            {**row, "label": after}
            if isinstance(row, dict)
            and row.get("code") == "building_approval"
            and row.get("label") == before
            else row
            for row in steps
        ]
        if changed != steps:
            conn.execute(
                sa.text("UPDATE ra_formula_versions SET signoff_steps = :s WHERE id = :i"),
                {"s": json.dumps(changed), "i": version_id},
            )


def upgrade():
    _steps(forward=True)


def downgrade():
    _steps(forward=False)
