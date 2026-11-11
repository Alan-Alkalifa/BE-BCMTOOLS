"""Disasters, Master building, On-site capacity and the building approver step

- Incidents are called disasters: the Location menus (Disasters, Disaster guidebook) and the
  BCM Admin / BCM Management role descriptions. Codes, routes (/crises) and API paths stay. A
  label or description an admin changed is kept.
- Permission location.master (Administration > Master building), granted to BCM Admin. The
  menu itself is added by `flask rbac sync`, which runs after the migrations.
- ra_locations.onsite_capacity: how many people the building can hold on site.
- ra_assessments.building_pending: the building was new and waiting for approval when the RA
  was submitted, so its version's building_pending steps sign it too.
- Every stored sign-off step list gets the building approver step (condition
  building_pending, after the others), unless it already has a building_pending step. It
  signs only RAs of new buildings waiting for approval, which could not be submitted before.

Revision ID: e4a8c2f6b9d1
Revises: d7f3b9a2c5e8
Create Date: 2026-11-11 10:00:00.000000

MySQL commits DDL immediately, so every step checks what is already there.
"""

import json

import sqlalchemy as sa
from alembic import op

revision = "e4a8c2f6b9d1"
down_revision = "d7f3b9a2c5e8"
branch_labels = None
depends_on = None

# (table, column, code, old, new)
WORDING = (
    ("menus", "label", "locations.crises", "Incidents", "Disasters"),
    ("menus", "label", "locations.guidebook", "Incident guidebook", "Disaster guidebook"),
    (
        "roles",
        "description",
        "bcm_admin",
        "Works on every SCCA and RA: monitoring, the approval board, the settings, incidents and"
        " the incident guidebook.",
        "Works on every SCCA and RA: monitoring, the approval board, the settings, disasters and"
        " the disaster guidebook.",
    ),
    (
        "roles",
        "description",
        "bcm_management",
        "Watches every SCCA in Monitoring and opens SCCAs and RAs read-only; declares and closes"
        " incidents.",
        "Watches every SCCA in Monitoring and opens SCCAs and RAs read-only; declares and closes"
        " disasters.",
    ),
)

PERMISSION = "location.master"
PERMISSION_DESCRIPTION = (
    "See Administration > Master building: every building and branch (adding and editing need"
    " RA edit rights)"
)
GRANTED_TO = ("bcm_admin",)
MENU = "admin.buildings"

STEP = {
    "code": "building_approval",
    "label": "Building approved by",
    "title": "Building approver (the building waits for approval)",
    "mandatory": True,
    "signer_mode": "default",
    "signer_roles": [],
    "report_box": None,
    "condition": "building_pending",
}


def _tables() -> set[str]:
    return set(sa.inspect(op.get_bind()).get_table_names())


def _columns(table: str) -> set[str]:
    return {column["name"] for column in sa.inspect(op.get_bind()).get_columns(table)}


def _wording(forward: bool) -> None:
    conn = op.get_bind()
    tables = _tables()
    for table, column, code, old, new in WORDING:
        if table not in tables:
            continue
        before, after = (old, new) if forward else (new, old)
        conn.execute(
            sa.text(
                f"UPDATE {table} SET {column} = :after"  # noqa: S608 (names from WORDING)
                f" WHERE code = :code AND {column} = :before"
            ),
            {"code": code, "before": before, "after": after},
        )


def _permission_id(conn):
    return conn.execute(
        sa.text("SELECT id FROM permissions WHERE code = :c"), {"c": PERMISSION}
    ).scalar()


def _grant() -> None:
    if not {"permissions", "roles", "role_permissions"} <= _tables():
        return
    conn = op.get_bind()
    if not _permission_id(conn):
        conn.execute(
            sa.text(
                "INSERT INTO permissions (code, module, description) VALUES (:c, 'location', :d)"
            ),
            {"c": PERMISSION, "d": PERMISSION_DESCRIPTION},
        )
    perm_id = _permission_id(conn)
    for role in GRANTED_TO:
        role_id = conn.execute(
            sa.text("SELECT id FROM roles WHERE code = :c"), {"c": role}
        ).scalar()
        if not role_id:
            continue
        granted = conn.execute(
            sa.text("SELECT 1 FROM role_permissions WHERE role_id = :r AND permission_id = :p"),
            {"r": role_id, "p": perm_id},
        ).scalar()
        if not granted:
            conn.execute(
                sa.text("INSERT INTO role_permissions (role_id, permission_id) VALUES (:r, :p)"),
                {"r": role_id, "p": perm_id},
            )
    if "users" in _tables() and "permissions_version" in _columns("users"):
        conn.execute(sa.text("UPDATE users SET permissions_version = permissions_version + 1"))


def _revoke() -> None:
    if "permissions" not in _tables():
        return
    conn = op.get_bind()
    perm_id = _permission_id(conn)
    if "menus" in _tables():
        conn.execute(sa.text("DELETE FROM menus WHERE code = :c"), {"c": MENU})
    if not perm_id:
        return
    if "role_permissions" in _tables():
        conn.execute(
            sa.text("DELETE FROM role_permissions WHERE permission_id = :p"), {"p": perm_id}
        )
    conn.execute(sa.text("DELETE FROM permissions WHERE id = :p"), {"p": perm_id})


def _load(value):
    if value is None:
        return None
    return json.loads(value) if isinstance(value, (str, bytes)) else value


def _steps(forward: bool) -> None:
    if "ra_formula_versions" not in _tables():
        return
    conn = op.get_bind()
    rows = conn.execute(
        sa.text("SELECT id, signoff_steps FROM ra_formula_versions WHERE signoff_steps IS NOT NULL")
    ).all()
    for version_id, raw in rows:
        steps = _load(raw)
        if not isinstance(steps, list):
            continue
        if forward:
            if any(isinstance(row, dict) and row.get("condition") == "building_pending"
                   for row in steps) or any(
                isinstance(row, dict) and row.get("code") == STEP["code"] for row in steps
            ):  # fmt: skip
                continue
            changed = [*steps, dict(STEP)]
        else:
            changed = [
                row
                for row in steps
                if not (isinstance(row, dict) and row.get("condition") == "building_pending")
            ]
            for row in changed:
                if isinstance(row, dict):
                    row.pop("condition", None)
            if changed == steps:
                continue
        conn.execute(
            sa.text("UPDATE ra_formula_versions SET signoff_steps = :s WHERE id = :i"),
            {"s": json.dumps(changed), "i": version_id},
        )


def upgrade():
    _wording(forward=True)
    _grant()
    tables = _tables()
    if "ra_locations" in tables and "onsite_capacity" not in _columns("ra_locations"):
        op.add_column("ra_locations", sa.Column("onsite_capacity", sa.Integer(), nullable=True))
    if "ra_assessments" in tables and "building_pending" not in _columns("ra_assessments"):
        op.add_column(
            "ra_assessments",
            sa.Column("building_pending", sa.Boolean(), nullable=False, server_default="0"),
        )
    _steps(forward=True)


def downgrade():
    _steps(forward=False)
    tables = _tables()
    if "ra_assessments" in tables and "building_pending" in _columns("ra_assessments"):
        op.drop_column("ra_assessments", "building_pending")
    if "ra_locations" in tables and "onsite_capacity" in _columns("ra_locations"):
        op.drop_column("ra_locations", "onsite_capacity")
    _revoke()
    _wording(forward=False)
