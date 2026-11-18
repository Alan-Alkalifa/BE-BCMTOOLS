"""BIANCA: the business impact analysis (BIA) tables, and its permissions

- Tables: `bianca_assessments` (Sign Off Page, RA Questionnaire and the notes under the
  tables), `bianca_functions` (Part 1, 3 and 4), `bianca_it_dependencies` (Part 2a),
  `bianca_dependencies` (Part 2b), `bianca_signoffs` and `bianca_approval_events`.
- Permissions `bianca.*`, granted to the roles that exist, as services/admin/rbac.py
  (BIANCA_GRANTS) grants them to a new database. The BIANCA menus are added by
  `flask rbac sync`, which runs after the migrations. The application and office-location
  masters are the existing `applications` and `ra_locations` tables.

Revision ID: f2a9c6b3d8e1
Revises: c9e4a7f2b5d1
Create Date: 2026-11-16 10:00:00.000000

"""

import sqlalchemy as sa
from alembic import op

revision = "f2a9c6b3d8e1"
down_revision = "c9e4a7f2b5d1"
branch_labels = None
depends_on = None

PERMISSIONS = [
    ("bianca.access", "See the BIANCA menu and open the BIAs you take part in"),
    ("bianca.create", "Create a new BIA (on the web or by uploading the Excel template)"),
    ("bianca.view_all", "Open and list every BIA"),
    ("bianca.report.download", "Download the Excel and PDF of a BIA"),
    (
        "bianca.monitor",
        "See BIANCA Monitoring: KPIs, the register of BIAs, bottlenecks and exports",
    ),
    (
        "bianca.approval.manage",
        "Use the BCM approval board: nudge, reassign a step, approve on behalf",
    ),
]
GRANTS = {
    "administrator": [code for code, _ in PERMISSIONS],
    "bcm_admin": [code for code, _ in PERMISSIONS],
    "bcm_management": [
        "bianca.access",
        "bianca.view_all",
        "bianca.report.download",
        "bianca.monitor",
    ],
    "bcm_user": ["bianca.access", "bianca.create", "bianca.report.download"],
    "viewer": ["bianca.access"],
}


def _id(conn, table, code):
    assert table in {"permissions", "roles"}
    query = f"SELECT id FROM {table} WHERE code = :c"  # noqa: S608 (table from the set above)
    return conn.execute(sa.text(query), {"c": code}).scalar()


def _seed_access(conn):
    for code, description in PERMISSIONS:
        if not _id(conn, "permissions", code):
            conn.execute(
                sa.text(
                    "INSERT INTO permissions (code, module, description)"
                    " VALUES (:c, 'bianca', :d)"
                ),
                {"c": code, "d": description},
            )
    for role, codes in GRANTS.items():
        role_id = _id(conn, "roles", role)
        if not role_id:
            continue
        for code in codes:
            permission_id = _id(conn, "permissions", code)
            exists = conn.execute(
                sa.text("SELECT 1 FROM role_permissions WHERE role_id = :r AND permission_id = :p"),
                {"r": role_id, "p": permission_id},
            ).scalar()
            if not exists:
                conn.execute(
                    sa.text(
                        "INSERT INTO role_permissions (role_id, permission_id) VALUES (:r, :p)"
                    ),
                    {"r": role_id, "p": permission_id},
                )
    # Everyone reloads their permissions and menu on the next request.
    conn.execute(sa.text("UPDATE users SET permissions_version = permissions_version + 1"))


def _text(name):
    return sa.Column(name, sa.Text(), nullable=True)


def upgrade() -> None:
    op.create_table(
        "bianca_assessments",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("ref_no", sa.String(20), nullable=True, unique=True),
        sa.Column("directorate", sa.String(255), nullable=True, index=True),
        sa.Column("sub_directorate", sa.String(255), nullable=True, index=True),
        sa.Column("org_group", sa.String(255), nullable=True, index=True),
        _text("group_description"),
        sa.Column(
            "main_location_id",
            sa.Integer(),
            sa.ForeignKey("ra_locations.id", ondelete="RESTRICT"),
            nullable=True,
            index=True,
        ),
        sa.Column("main_floor", sa.String(64), nullable=True),
        sa.Column(
            "alt_location_id",
            sa.Integer(),
            sa.ForeignKey("ra_locations.id", ondelete="RESTRICT"),
            nullable=True,
            index=True,
        ),
        sa.Column("alt_floor", sa.String(64), nullable=True),
        _text("recovery_strategy"),
        sa.Column("bcm_coordinator", sa.String(255), nullable=True),
        sa.Column("bcm_coordinator_nik", sa.String(64), nullable=True),
        sa.Column("bcm_coordinator_phone", sa.String(64), nullable=True),
        sa.Column("bcm_coordinator_email", sa.String(255), nullable=True),
        sa.Column("bcm_alternate", sa.String(255), nullable=True),
        sa.Column("bcm_alternate_nik", sa.String(64), nullable=True),
        sa.Column("bcm_alternate_phone", sa.String(64), nullable=True),
        sa.Column("bcm_alternate_email", sa.String(255), nullable=True),
        sa.Column("ra_considers_bc", sa.Boolean(), nullable=True),
        _text("ra_tools"),
        sa.Column("ra_controls_included", sa.Boolean(), nullable=True),
        _text("ra_justification"),
        sa.Column("staff_senior", sa.Integer(), nullable=True),
        sa.Column("staff_middle", sa.Integer(), nullable=True),
        sa.Column("staff_manager", sa.Integer(), nullable=True),
        sa.Column("staff_non_staff", sa.Integer(), nullable=True),
        sa.Column("staff_others", sa.Integer(), nullable=True),
        sa.Column("staff_others_note", sa.String(255), nullable=True),
        sa.Column("ra_completed", sa.Boolean(), nullable=True),
        _text("loss_formula"),
        _text("justification_regulatory"),
        _text("justification_customer"),
        _text("justification_rto"),
        _text("justification_dependency"),
        sa.Column("status", sa.String(20), nullable=False, server_default="draft", index=True),
        sa.Column("pending_role", sa.String(40), nullable=True),
        sa.Column("input_method", sa.String(10), nullable=False, server_default="web"),
        sa.Column("submitted_at", sa.DateTime(), nullable=True),
        sa.Column("finalised_at", sa.DateTime(), nullable=True),
        sa.Column(
            "created_by_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=True, index=True
        ),
        sa.Column("updated_by_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
    )
    op.create_table(
        "bianca_functions",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "assessment_id",
            sa.Integer(),
            sa.ForeignKey("bianca_assessments.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
        sa.Column("seq", sa.SmallInteger(), nullable=False),
        sa.Column("name", sa.String(255), nullable=False),
        sa.Column("loss", sa.JSON(), nullable=True),
        sa.Column("regulatory_scores", sa.JSON(), nullable=True),
        sa.Column("customer_scores", sa.JSON(), nullable=True),
        sa.Column("suggested_mtd", sa.String(16), nullable=True),
        sa.Column("expected_mtd", sa.String(16), nullable=True),
        sa.Column("category", sa.String(32), nullable=True, index=True),
        sa.Column("planned_capacity", sa.String(8), nullable=True),
        sa.Column("total_staff", sa.Integer(), nullable=True),
        sa.Column("staff_required", sa.Integer(), nullable=True),
        sa.Column("recovery_level", sa.String(8), nullable=True),
        _text("prioritization_strategy"),
        _text("outstanding_strategy"),
        sa.Column("alt_site_strategy", sa.String(128), nullable=True),
        sa.Column("seats_current", sa.Integer(), nullable=True),
        sa.Column("seats_required", sa.Integer(), nullable=True),
        sa.Column("res_pc", sa.Integer(), nullable=True),
        sa.Column("res_phone", sa.Integer(), nullable=True),
        sa.Column("res_fax", sa.Integer(), nullable=True),
        sa.Column("res_copier", sa.Integer(), nullable=True),
        _text("res_others"),
        _text("vital_record"),
        _text("vital_record_location"),
        _text("description"),
        sa.Column("frequency", sa.String(64), nullable=True),
        _text("critical_timings"),
        _text("critical_activity"),
        sa.UniqueConstraint("assessment_id", "seq"),
    )
    op.create_table(
        "bianca_it_dependencies",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "function_id",
            sa.Integer(),
            sa.ForeignKey("bianca_functions.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
        sa.Column("seq", sa.SmallInteger(), nullable=False),
        sa.Column(
            "application_id",
            sa.Integer(),
            sa.ForeignKey("applications.id", ondelete="RESTRICT"),
            nullable=True,
            index=True,
        ),
        sa.Column("application_name", sa.String(255), nullable=True),
        sa.Column("is_other", sa.Boolean(), nullable=False, server_default="0"),
        sa.Column("rto", sa.String(64), nullable=True),
        sa.Column("rpo", sa.String(64), nullable=True),
        sa.Column("workaround", sa.String(3), nullable=True),
        sa.Column("backlog_hours", sa.Numeric(8, 2), nullable=True),
        sa.Column("system_usage", sa.String(32), nullable=True),
        _text("gaps"),
        sa.Column("daat_hours", sa.Numeric(8, 2), nullable=True),
        sa.UniqueConstraint("function_id", "seq"),
    )
    op.create_table(
        "bianca_dependencies",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "function_id",
            sa.Integer(),
            sa.ForeignKey("bianca_functions.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
        sa.Column("seq", sa.SmallInteger(), nullable=False),
        *[
            sa.Column(f"{side}_{field}", sa.String(length), nullable=True)
            for side in ("up", "down")
            for field, length in (
                ("name", 255),
                ("capacity", 8),
                ("mtd", 16),
                ("sla", 64),
                ("outsourced", 3),
                ("material", 3),
            )
        ],
        sa.UniqueConstraint("function_id", "seq"),
    )
    op.create_table(
        "bianca_signoffs",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "assessment_id",
            sa.Integer(),
            sa.ForeignKey("bianca_assessments.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("role", sa.String(40), nullable=False),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=True, index=True),
        sa.Column("name", sa.String(255), nullable=True),
        sa.Column("designation", sa.String(255), nullable=True),
        sa.Column("status", sa.String(10), nullable=True),
        sa.Column("decided_at", sa.DateTime(), nullable=True),
        _text("decision_note"),
        sa.Column("pending_since", sa.DateTime(), nullable=True),
        sa.Column("reminders_sent", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("last_reminded_at", sa.DateTime(), nullable=True),
        sa.Column("escalated_at", sa.DateTime(), nullable=True),
        sa.Column("on_behalf_by_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
        sa.UniqueConstraint("assessment_id", "role"),
    )
    op.create_table(
        "bianca_approval_events",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "assessment_id",
            sa.Integer(),
            sa.ForeignKey("bianca_assessments.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
        sa.Column("action", sa.String(24), nullable=False),
        sa.Column("role", sa.String(40), nullable=True),
        sa.Column("actor_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
        _text("note"),
        sa.Column("from_user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
        sa.Column("to_user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
    )
    _seed_access(op.get_bind())


def downgrade() -> None:
    conn = op.get_bind()
    conn.execute(
        sa.text(
            "DELETE FROM role_permissions WHERE permission_id IN "
            "(SELECT id FROM permissions WHERE code LIKE 'bianca.%')"
        )
    )
    conn.execute(sa.text("DELETE FROM menus WHERE code = 'bianca' OR code LIKE 'bianca.%'"))
    conn.execute(sa.text("DELETE FROM permissions WHERE code LIKE 'bianca.%'"))
    for table in (
        "bianca_approval_events",
        "bianca_signoffs",
        "bianca_dependencies",
        "bianca_it_dependencies",
        "bianca_functions",
        "bianca_assessments",
    ):
        op.drop_table(table)
