"""SCCA in three menus: Monitoring, Manage and Approval

- Permissions `scca.monitor`, `scca.approval.manage`, `scca.settings.manage`; BCM Admin and
  Administrator get all three; a new read-only "BCM Management" role gets Monitoring.
- Menus: "Assessments" becomes "Manage" (/scca/manage; a label or order an admin changed is
  kept), "New assessment" leaves the menu (it is a button on Manage), "Monitoring" and
  "Approval" are added, and "SCCA settings" under Administration.
- Data: the application owner as a user (department), the SCCA a renewal renews, the
  reminder clock and on-behalf approvals on sign-off steps, the reassign/on-behalf details on
  approval events, evidence files, renewal notices sent, and one row of SCCA settings.
- Existing data: owners are matched to users by name or email; steps pending now start their
  reminder clock at their last approval event (or the submission).

Revision ID: 3b9d5f7a1c2e
Revises: f1a7c3d9e5b2
Create Date: 2026-10-20 13:00:00.000000

"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import mysql

revision = "3b9d5f7a1c2e"
down_revision = "f1a7c3d9e5b2"
branch_labels = None
depends_on = None

NEW_PERMISSIONS = [
    ("scca.monitor", "scca", "See SCCA Monitoring: KPIs, renewals, register, bottlenecks, exports"),
    (
        "scca.approval.manage",
        "scca",
        "Use the BCM approval board: nudge, reassign a step, approve on behalf",
    ),
    ("scca.settings.manage", "scca", "Edit the SCCA reminder, escalation and renewal rules"),
]
MANAGEMENT_ROLE = (
    "bcm_management",
    "BCM Management",
    "Watches every SCCA in Monitoring and opens them read-only; does not edit or approve.",
    ("scca.access", "scca.view_all", "scca.report.download", "scca.monitor"),
)
GRANT_ALL_NEW = ("administrator", "bcm_admin")


def _id(conn, table, code):
    assert table in {"permissions", "roles", "menus"}
    query = f"SELECT id FROM {table} WHERE code = :c"  # noqa: S608 (table from the set above)
    return conn.execute(sa.text(query), {"c": code}).scalar()


def _grant(conn, role_id, perm_id):
    exists = conn.execute(
        sa.text("SELECT 1 FROM role_permissions WHERE role_id = :r AND permission_id = :p"),
        {"r": role_id, "p": perm_id},
    ).scalar()
    if not exists:
        conn.execute(
            sa.text("INSERT INTO role_permissions (role_id, permission_id) VALUES (:r, :p)"),
            {"r": role_id, "p": perm_id},
        )


def _add_menu(conn, code, label, icon, route, parent, order, perm):
    if _id(conn, "menus", code):
        return
    conn.execute(
        sa.text(
            "INSERT INTO menus (code, label, icon, route, parent_id, sort_order, permission_id,"
            " is_active) VALUES (:c, :l, :i, :r, :pa, :o, :pe, 1)"
        ),
        {
            "c": code,
            "l": label,
            "i": icon,
            "r": route,
            "pa": _id(conn, "menus", parent),
            "o": order,
            "pe": _id(conn, "permissions", perm),
        },
    )


def _seed_access(conn):
    for code, module, description in NEW_PERMISSIONS:
        if not _id(conn, "permissions", code):
            conn.execute(
                sa.text("INSERT INTO permissions (code, module, description) VALUES (:c, :m, :d)"),
                {"c": code, "m": module, "d": description},
            )
    for role in GRANT_ALL_NEW:
        role_id = _id(conn, "roles", role)
        if role_id:
            for code, _module, _description in NEW_PERMISSIONS:
                _grant(conn, role_id, _id(conn, "permissions", code))
    code, name, description, codes = MANAGEMENT_ROLE
    if not _id(conn, "roles", code):
        conn.execute(
            sa.text(
                "INSERT INTO roles (code, name, description, is_system) VALUES (:c, :n, :d, 0)"
            ),
            {"c": code, "n": name, "d": description},
        )
    role_id = _id(conn, "roles", code)
    for perm in codes:
        perm_id = _id(conn, "permissions", perm)
        if perm_id:
            _grant(conn, role_id, perm_id)

    # "Assessments" becomes "Manage"; keep a label or order the admins changed.
    old = conn.execute(
        sa.text("SELECT id, label, sort_order FROM menus WHERE code = 'scca.assessments'")
    ).first()
    if old is not None and not _id(conn, "menus", "scca.manage"):
        conn.execute(
            sa.text(
                "UPDATE menus SET code = 'scca.manage', route = '/scca/manage', label = :l,"
                " sort_order = :o WHERE id = :i"
            ),
            {
                "l": "Manage" if old.label == "Assessments" else old.label,
                "o": 20 if old.sort_order == 10 else old.sort_order,
                "i": old.id,
            },
        )
    conn.execute(sa.text("DELETE FROM menus WHERE code = 'scca.new'"))
    _add_menu(
        conn,
        "scca.monitoring",
        "Monitoring",
        "i-lucide-chart-column",
        "/scca/monitoring",
        "scca",
        10,
        "scca.monitor",
    )
    _add_menu(
        conn,
        "scca.manage",
        "Manage",
        "i-lucide-list-checks",
        "/scca/manage",
        "scca",
        20,
        "scca.access",
    )
    _add_menu(
        conn,
        "scca.approval",
        "Approval",
        "i-lucide-badge-check",
        "/scca/approval",
        "scca",
        30,
        "scca.access",
    )
    _add_menu(
        conn,
        "admin.scca_settings",
        "SCCA settings",
        "i-lucide-sliders-horizontal",
        "/admin/settings/scca",
        "admin",
        45,
        "scca.settings.manage",
    )
    # Everyone reloads their permissions and menu on the next request.
    conn.execute(sa.text("UPDATE users SET permissions_version = permissions_version + 1"))


def _create_tables():
    op.create_table(
        "scca_attachments",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "assessment_id",
            sa.Integer(),
            sa.ForeignKey("scca_assessments.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
        sa.Column("purpose", sa.String(32), nullable=False),
        sa.Column("filename", sa.String(255), nullable=False),
        sa.Column("content_type", sa.String(100), nullable=False),
        sa.Column("size", sa.Integer(), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column(
            "data", sa.LargeBinary().with_variant(mysql.MEDIUMBLOB(), "mysql"), nullable=False
        ),
        sa.Column("uploaded_by_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
    )
    op.create_table(
        "scca_notices",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "assessment_id",
            sa.Integer(),
            sa.ForeignKey("scca_assessments.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("sent_at", sa.DateTime(), nullable=False),
        sa.Column("email_outbox_id", sa.Integer(), nullable=True),
    )
    op.create_table(
        "scca_settings",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("reminders_enabled", sa.Boolean(), nullable=False, server_default="1"),
        sa.Column("reminder_after_days", sa.Integer(), nullable=False, server_default="3"),
        sa.Column("reminder_every_days", sa.Integer(), nullable=False, server_default="2"),
        sa.Column("escalate_after_days", sa.Integer(), nullable=False, server_default="7"),
        sa.Column("extra_escalation_emails", sa.JSON(), nullable=False),
        sa.Column("renewal_notice_days", sa.JSON(), nullable=False),
        sa.Column("overdue_repeat_days", sa.Integer(), nullable=False, server_default="30"),
        sa.Column("window_start_hour", sa.Integer(), nullable=False, server_default="8"),
        sa.Column("window_end_hour", sa.Integer(), nullable=False, server_default="17"),
        sa.Column(
            "updated_by_id",
            sa.Integer(),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
    )


def _add_columns():
    with op.batch_alter_table("scca_assessments") as batch:
        batch.add_column(sa.Column("application_owner_user_id", sa.Integer(), nullable=True))
        batch.add_column(sa.Column("renewal_of_id", sa.Integer(), nullable=True))
        batch.create_foreign_key(
            "fk_scca_assessments_owner_user",
            "users",
            ["application_owner_user_id"],
            ["id"],
            ondelete="SET NULL",
        )
        batch.create_foreign_key(
            "fk_scca_assessments_renewal_of",
            "scca_assessments",
            ["renewal_of_id"],
            ["id"],
            ondelete="SET NULL",
        )
        batch.create_index(
            "ix_scca_assessments_application_owner_user_id", ["application_owner_user_id"]
        )
        batch.create_index("ix_scca_assessments_renewal_of_id", ["renewal_of_id"])
    with op.batch_alter_table("scca_signoffs") as batch:
        batch.add_column(sa.Column("pending_since", sa.DateTime(), nullable=True))
        batch.add_column(
            sa.Column("reminders_sent", sa.Integer(), nullable=False, server_default="0")
        )
        batch.add_column(sa.Column("last_reminded_at", sa.DateTime(), nullable=True))
        batch.add_column(sa.Column("escalated_at", sa.DateTime(), nullable=True))
        batch.add_column(sa.Column("on_behalf_by_id", sa.Integer(), nullable=True))
        batch.add_column(sa.Column("attachment_id", sa.Integer(), nullable=True))
        batch.create_foreign_key(
            "fk_scca_signoffs_on_behalf_by", "users", ["on_behalf_by_id"], ["id"]
        )
        batch.create_foreign_key(
            "fk_scca_signoffs_attachment",
            "scca_attachments",
            ["attachment_id"],
            ["id"],
            ondelete="SET NULL",
        )
    with op.batch_alter_table("scca_approval_events") as batch:
        batch.alter_column(
            "action", existing_type=sa.String(12), type_=sa.String(24), existing_nullable=False
        )
        batch.add_column(sa.Column("from_user_id", sa.Integer(), nullable=True))
        batch.add_column(sa.Column("to_user_id", sa.Integer(), nullable=True))
        batch.add_column(sa.Column("attachment_id", sa.Integer(), nullable=True))
        batch.create_foreign_key("fk_scca_events_from_user", "users", ["from_user_id"], ["id"])
        batch.create_foreign_key("fk_scca_events_to_user", "users", ["to_user_id"], ["id"])
        batch.create_foreign_key(
            "fk_scca_events_attachment",
            "scca_attachments",
            ["attachment_id"],
            ["id"],
            ondelete="SET NULL",
        )


def _backfill(conn):
    conn.execute(
        sa.text(
            "INSERT INTO scca_settings (extra_escalation_emails, renewal_notice_days)"
            " VALUES ('[]', '[90, 30, 7]')"
        )
    )
    # Owners: a name (or email) that matches exactly one active user.
    users = conn.execute(
        sa.text("SELECT id, display_name, email FROM users WHERE is_active = 1")
    ).all()
    by_key: dict[str, set[int]] = {}
    for user_id, name, email in users:
        for key in (name, email):
            if key:
                by_key.setdefault(key.strip().lower(), set()).add(user_id)
    for row_id, owner in conn.execute(
        sa.text(
            "SELECT id, application_owner FROM scca_assessments WHERE application_owner IS NOT NULL"
        )
    ).all():
        match = by_key.get(owner.strip().lower(), set())
        if len(match) == 1:
            conn.execute(
                sa.text("UPDATE scca_assessments SET application_owner_user_id = :u WHERE id = :i"),
                {"u": next(iter(match)), "i": row_id},
            )
    # The reminder clock of steps pending now.
    pending = conn.execute(
        sa.text(
            "SELECT s.id, a.id, a.submitted_at FROM scca_signoffs s"
            " JOIN scca_assessments a ON a.id = s.assessment_id"
            " WHERE a.status = 'in_approval' AND s.role = a.pending_role"
        )
    ).all()
    for signoff_id, assessment_id, submitted_at in pending:
        last = conn.execute(
            sa.text(
                "SELECT MAX(created_at) FROM scca_approval_events WHERE assessment_id = :a"
                " AND action IN ('submitted', 'approved')"
            ),
            {"a": assessment_id},
        ).scalar()
        conn.execute(
            sa.text("UPDATE scca_signoffs SET pending_since = :t WHERE id = :i"),
            {"t": last or submitted_at, "i": signoff_id},
        )


def upgrade():
    _create_tables()
    _add_columns()
    conn = op.get_bind()
    _backfill(conn)
    _seed_access(conn)


def downgrade():
    conn = op.get_bind()
    # Access: back to "Assessments" + "New assessment"; drop the new permissions and role.
    conn.execute(
        sa.text(
            "DELETE FROM menus WHERE code IN ('scca.monitoring', 'scca.approval',"
            " 'admin.scca_settings')"
        )
    )
    manage = conn.execute(
        sa.text("SELECT id, label, sort_order FROM menus WHERE code = 'scca.manage'")
    ).first()
    if manage is not None:
        conn.execute(
            sa.text(
                "UPDATE menus SET code = 'scca.assessments', route = '/scca', label = :l,"
                " sort_order = :o WHERE id = :i"
            ),
            {
                "l": "Assessments" if manage.label == "Manage" else manage.label,
                "o": 10 if manage.sort_order == 20 else manage.sort_order,
                "i": manage.id,
            },
        )
        _add_menu(
            conn,
            "scca.new",
            "New assessment",
            "i-lucide-file-plus",
            "/scca/new",
            "scca",
            20,
            "scca.create",
        )
    role_id = _id(conn, "roles", MANAGEMENT_ROLE[0])
    if role_id:
        conn.execute(sa.text("DELETE FROM roles WHERE id = :i"), {"i": role_id})
    for code, _module, _description in NEW_PERMISSIONS:
        conn.execute(sa.text("DELETE FROM permissions WHERE code = :c"), {"c": code})
    conn.execute(sa.text("UPDATE users SET permissions_version = permissions_version + 1"))

    # Approval events the old code does not know, then the schema.
    conn.execute(
        sa.text(
            "DELETE FROM scca_approval_events WHERE action IN ('reassigned', 'nudged',"
            " 'reminded', 'escalated')"
        )
    )
    conn.execute(
        sa.text(
            "UPDATE scca_approval_events SET action = 'approved'"
            " WHERE action = 'approved_on_behalf'"
        )
    )
    with op.batch_alter_table("scca_approval_events") as batch:
        batch.drop_constraint("fk_scca_events_attachment", type_="foreignkey")
        batch.drop_constraint("fk_scca_events_to_user", type_="foreignkey")
        batch.drop_constraint("fk_scca_events_from_user", type_="foreignkey")
        batch.drop_column("attachment_id")
        batch.drop_column("to_user_id")
        batch.drop_column("from_user_id")
        batch.alter_column(
            "action", existing_type=sa.String(24), type_=sa.String(12), existing_nullable=False
        )
    with op.batch_alter_table("scca_signoffs") as batch:
        batch.drop_constraint("fk_scca_signoffs_attachment", type_="foreignkey")
        batch.drop_constraint("fk_scca_signoffs_on_behalf_by", type_="foreignkey")
        for column in (
            "attachment_id",
            "on_behalf_by_id",
            "escalated_at",
            "last_reminded_at",
            "reminders_sent",
            "pending_since",
        ):
            batch.drop_column(column)
    with op.batch_alter_table("scca_assessments") as batch:
        batch.drop_constraint("fk_scca_assessments_renewal_of", type_="foreignkey")
        batch.drop_constraint("fk_scca_assessments_owner_user", type_="foreignkey")
        batch.drop_index("ix_scca_assessments_renewal_of_id")
        batch.drop_index("ix_scca_assessments_application_owner_user_id")
        batch.drop_column("renewal_of_id")
        batch.drop_column("application_owner_user_id")
    for table in ("scca_settings", "scca_notices", "scca_attachments"):
        op.drop_table(table)
