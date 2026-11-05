"""ra_assessments.profile_snapshot: the building's profile as it was at the final approval

- Column profile_snapshot (JSON, nullable): contacts, occupants, recovery team and call tree
  kept when an RA is finally approved, so its PDF and Excel keep showing them after the
  building's profile is edited. Cleared when the RA goes back to draft.
- Approved RAs get the building's current profile (the best record left of it), dated with
  their approval.

Revision ID: a7c2e5d9f1b3
Revises: f3a8d1c6b2e9
Create Date: 2026-11-04 15:00:00.000000

MySQL commits DDL immediately, so every step checks what is already there.
"""

import json

import sqlalchemy as sa
from alembic import op

revision = "a7c2e5d9f1b3"
down_revision = "f3a8d1c6b2e9"
branch_labels = None
depends_on = None

TABLE = "ra_assessments"
COLUMN = "profile_snapshot"

# Each part of the profile: its table and the fields the reports read (as in
# app/services/ra/locations.py PROFILE_FIELDS).
PARTS = {
    "contacts": (
        "ra_location_contacts",
        ("kind", "name", "phone", "group_name", "floor", "address"),
    ),
    "occupants": (
        "ra_location_occupants",
        (
            "division_id", "floor", "directorate", "unit_name", "company", "employee_count",
            "disabled_count", "pregnant_count", "pregnant_due_dates", "shift_work", "shift_times",
            "mtd", "has_bcp", "alternate_site", "remarks",
        ),
    ),
    "recovery_team": (
        "ra_location_recovery_team",
        ("team", "role", "name", "mobile", "home_phone"),
    ),
    "call_tree": (
        "ra_location_call_tree",
        ("level", "caller", "contact_name", "division", "mobile", "home_phone"),
    ),
}  # fmt: skip
BOOLEANS = {"shift_work", "has_bcp", "alternate_site"}


def _columns() -> set[str]:
    return {column["name"] for column in sa.inspect(op.get_bind()).get_columns(TABLE)}


def _profile(bind, location_id: int, taken_at) -> dict:
    if hasattr(taken_at, "isoformat"):
        taken_at = taken_at.isoformat(timespec="seconds")
    snapshot: dict = {"taken_at": str(taken_at).replace(" ", "T")[:19] if taken_at else None}
    for part, (table, fields) in PARTS.items():
        rows = bind.execute(
            sa.text(
                f"SELECT seq, {', '.join(fields)} FROM {table} "  # noqa: S608 (fixed names)
                "WHERE location_id = :location ORDER BY seq, id"
            ),
            {"location": location_id},
        ).mappings()
        snapshot[part] = [
            {
                key: (bool(value) if key in BOOLEANS and value is not None else value)
                for key, value in row.items()
            }
            for row in rows
        ]
    return snapshot


def upgrade():
    if COLUMN not in _columns():
        op.add_column(TABLE, sa.Column(COLUMN, sa.JSON(), nullable=True))
    bind = op.get_bind()
    approved = bind.execute(
        sa.text(
            "SELECT id, location_id, approved_at FROM ra_assessments "
            "WHERE status = 'approved' AND profile_snapshot IS NULL"
        )
    ).all()
    for assessment_id, location_id, approved_at in approved:
        bind.execute(
            sa.text("UPDATE ra_assessments SET profile_snapshot = :snapshot WHERE id = :id"),
            {"snapshot": json.dumps(_profile(bind, location_id, approved_at)), "id": assessment_id},
        )


def downgrade():
    if COLUMN in _columns():
        op.drop_column(TABLE, COLUMN)
