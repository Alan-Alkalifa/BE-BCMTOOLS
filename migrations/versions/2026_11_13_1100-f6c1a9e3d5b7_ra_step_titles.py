"""RA sign-off steps worded like SCCA's: a title and a short name

A step's `label` is shown as its Title (the heading of the sign-off box, e.g. "Prepared by
Location Incident Coordinator (LIC)") and its `title` as its Short name (who signs it, e.g.
"LIC"), as SCCA's steps. The stored steps of every configuration version are reworded:

- A step still on its old default wording gets the new default.
- Any other step whose title is only a heading ending in "by" ("Checked by") gets its short name
  added to it ("Checked by Operational Risk"); its short name is kept.

The downgrade puts back the old default wording only.

Revision ID: f6c1a9e3d5b7
Revises: e4b8d2f6a1c3
Create Date: 2026-11-13 11:00:00.000000
"""

import json

import sqlalchemy as sa
from alembic import op

revision = "f6c1a9e3d5b7"
down_revision = "e4b8d2f6a1c3"
branch_labels = None
depends_on = None

# kind -> code -> ((old label, old title), (new label, new title)). "*": either kind.
WORDING = {
    "head_office": {
        "prepared_by": (
            ("Prepared by", "Location Incident Coordinator (LIC)"),
            ("Prepared by Location Incident Coordinator (LIC)", "LIC"),
        ),
        "acknowledged_by_unit": (
            ("Acknowledged by", "Unit Critical Business Function"),
            ("Acknowledged by Unit Critical Business Function", "Unit Critical Business Function"),
        ),
        "reviewed_by": (
            ("Reviewed by", "Alternate Location Incident Commander"),
            ("Reviewed by Alternate Location Incident Commander (LICOM)", "LICOM"),
        ),
        "acknowledged_by_bcm": (
            ("Acknowledged by", "Business Continuity Management Head"),
            ("Acknowledged by Business Continuity Management Head", "BCM Head"),
        ),
    },
    "branch": {
        "prepared_by": (("Prepared by", "BOSM"), ("Prepared by BOSM", "BOSM")),
        "approved_by": (
            ("Approved by", "Branch Manager (BM)"),
            ("Approved by Branch Manager (BM)", "Branch Manager"),
        ),
        "reviewed_by": (("Reviewed by", "NRSOH"), ("Reviewed by NRSOH", "NRSOH")),
    },
    "*": {
        "building_approval": (
            ("Building approved by", "Building approver (the building waits for approval)"),
            ("Building approved by Building Approver", "Building Approver"),
        ),
    },
}


def _load(value):
    if value is None:
        return None
    return json.loads(value) if isinstance(value, (str, bytes)) else value


def _reword(kind: str, row: dict, forward: bool) -> dict:
    code = row.get("code")
    pair = WORDING.get(kind, {}).get(code) or WORDING["*"].get(code)
    current = (row.get("label"), row.get("title"))
    if pair is not None:
        old, new = pair if forward else pair[::-1]
        if current == old:
            return {**row, "label": new[0], "title": new[1]}
    label, title = current
    if forward and isinstance(label, str) and label.endswith(" by") and title:
        return {**row, "label": f"{label} {title}"}
    return row


def _steps(forward: bool) -> None:
    if "ra_formula_versions" not in set(sa.inspect(op.get_bind()).get_table_names()):
        return
    conn = op.get_bind()
    rows = conn.execute(
        sa.text(
            "SELECT id, kind, signoff_steps FROM ra_formula_versions"
            " WHERE signoff_steps IS NOT NULL"
        )
    ).all()
    for version_id, kind, raw in rows:
        steps = _load(raw)
        if not isinstance(steps, list):
            continue
        changed = [_reword(kind, row, forward) if isinstance(row, dict) else row for row in steps]
        if changed == steps:
            continue
        conn.execute(
            sa.text("UPDATE ra_formula_versions SET signoff_steps = :s WHERE id = :i"),
            {"s": json.dumps(changed), "i": version_id},
        )


def upgrade():
    _steps(forward=True)


def downgrade():
    _steps(forward=False)
