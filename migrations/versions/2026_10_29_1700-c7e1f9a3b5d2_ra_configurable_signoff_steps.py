"""RA sign-off steps configurable like SCCA's

Each RA configuration version stores its sign-off steps in approval order
(ra_formula_versions.signoff_steps): code, label, title, required, who picks the signer
(chosen, default, fixed, the LIC or the LICOM), the roles that may sign and the report box.
They replace the label and title per fixed role (signoff_roles), which are carried over. The
live default and fixed signers per kind and step are kept in ra_step_signers.

Idempotent: MySQL commits DDL at once, so a re-run skips what already exists.

Revision ID: c7e1f9a3b5d2
Revises: a4c9e2f7b1d5
Create Date: 2026-10-29 17:00:00.000000
"""

import json

import sqlalchemy as sa
from alembic import op

revision = "c7e1f9a3b5d2"
down_revision = "a4c9e2f7b1d5"
branch_labels = None
depends_on = None

TABLE = "ra_formula_versions"
# The workbooks' steps (services/ra/texts.py DEFAULT_ROLES on 29 Oct 2026).
DEFAULTS = {
    "head_office": [
        ("prepared_by", "Prepared by", "Location Incident Coordinator (LIC)", "lic"),
        ("acknowledged_by_unit", "Acknowledged by", "Unit Critical Business Function", "chosen"),
        ("reviewed_by", "Reviewed by", "Alternate Location Incident Commander", "licom"),
        ("acknowledged_by_bcm", "Acknowledged by", "Business Continuity Management Head", "chosen"),
    ],
    "branch": [
        ("prepared_by", "Prepared by", "BOSM", "lic"),
        ("approved_by", "Approved by", "Branch Manager (BM)", "chosen"),
        ("reviewed_by", "Reviewed by", "NRSOH", "licom"),
    ],
}


def _columns(conn) -> set[str]:
    return {column["name"] for column in sa.inspect(conn).get_columns(TABLE)}


def _load(value):
    if value is None or isinstance(value, (dict, list)):
        return value
    return json.loads(value)


def upgrade():
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    if "ra_step_signers" not in inspector.get_table_names():
        op.create_table(
            "ra_step_signers",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("kind", sa.String(length=16), nullable=False),
            sa.Column("step_code", sa.String(length=32), nullable=False),
            sa.Column("user_id", sa.Integer(), nullable=True),
            sa.Column("updated_by_id", sa.Integer(), nullable=True),
            sa.Column("updated_at", sa.DateTime(), nullable=True),
            sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="SET NULL"),
            sa.ForeignKeyConstraint(["updated_by_id"], ["users.id"], ondelete="SET NULL"),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("kind", "step_code", name="uq_ra_step_signers_kind_code"),
        )
    columns = _columns(conn)
    if "signoff_steps" not in columns:
        op.add_column(TABLE, sa.Column("signoff_steps", sa.JSON(), nullable=True))
    if "signoff_roles" not in columns:
        return
    rows = conn.execute(sa.text(f"SELECT id, kind, signoff_roles FROM {TABLE}")).all()  # noqa: S608
    for version_id, kind, stored in rows:
        stored = _load(stored)
        if not stored:
            continue  # NULL: the default steps
        steps = [
            {
                "code": code,
                "label": ((stored.get(code) or {}).get("label") or "").strip() or label,
                "title": ((stored.get(code) or {}).get("title") or "").strip() or title,
                "mandatory": True,
                "signer_mode": mode,
                "signer_roles": [],
                "report_box": box,
            }
            for box, (code, label, title, mode) in enumerate(DEFAULTS.get(kind, []), start=1)
        ]
        conn.execute(
            sa.text(f"UPDATE {TABLE} SET signoff_steps = :steps WHERE id = :id"),  # noqa: S608
            {"steps": json.dumps(steps), "id": version_id},
        )
    with op.batch_alter_table(TABLE) as batch:
        batch.drop_column("signoff_roles")


def downgrade():
    conn = op.get_bind()
    columns = _columns(conn)
    if "signoff_roles" not in columns:
        op.add_column(TABLE, sa.Column("signoff_roles", sa.JSON(), nullable=True))
    if "signoff_steps" in columns:
        rows = conn.execute(sa.text(f"SELECT id, kind, signoff_steps FROM {TABLE}")).all()  # noqa: S608
        for version_id, kind, stored in rows:
            stored = _load(stored)
            if not stored:
                continue
            # Only the workbook's roles had a label and title; added steps are dropped.
            codes = {code for code, *_ in DEFAULTS.get(kind, [])}
            roles = {
                row["code"]: {"label": row.get("label"), "title": row.get("title")}
                for row in stored
                if row.get("code") in codes
            }
            conn.execute(
                sa.text(f"UPDATE {TABLE} SET signoff_roles = :roles WHERE id = :id"),  # noqa: S608
                {"roles": json.dumps(roles) if roles else None, "id": version_id},
            )
        with op.batch_alter_table(TABLE) as batch:
            batch.drop_column("signoff_steps")
    if "ra_step_signers" in sa.inspect(conn).get_table_names():
        op.drop_table("ra_step_signers")
