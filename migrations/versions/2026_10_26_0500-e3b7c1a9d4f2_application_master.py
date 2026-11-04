"""Application master; SCCA starts clean

- New table `applications` (code, name, category, RTO, RPO, description, active). SCCAs and
  their upstream/downstream applications link to it; interdependencies get `gaps_note`, the
  assessor's own gap notes next to the automatic ones.
- **Clean start:** every SCCA assessment is deleted with its ratings, interdependencies,
  recovery values, sign-offs, comments, approval events, attachments, notices and its activity
  in the audit log. Take a database backup first. The SCCA configuration (versions,
  questions, weights, lists, sign-off steps and signers, rating notes, recovery standards,
  reminder rules), users, roles, menus and email settings are kept. The downgrade restores
  the schema, not the deleted rows.
- The reasons for assessment get the `lookup` attribute: Annual review and System change pick
  an existing application, New application types a new code.
- Permissions `scca.application.view` / `scca.application.manage`, granted to the roles that
  manage the SCCA configuration (view also to the roles that read it), and the menu
  Administration > Applications.

Revision ID: e3b7c1a9d4f2
Revises: d5a3c9e1f7b4
Create Date: 2026-10-26 05:00:00.000000

"""

import json

import sqlalchemy as sa
from alembic import op

revision = "e3b7c1a9d4f2"
down_revision = "d5a3c9e1f7b4"
branch_labels = None
depends_on = None

PERMISSIONS = {
    "scca.application.view": "Read Administration > Applications, the application master",
    "scca.application.manage": (
        "Add, edit and deactivate applications in Administration > Applications"
    ),
}
# The assessment's own rows go with it (ON DELETE CASCADE); listed for the record.
ASSESSMENT_CHILDREN = (
    "scca_notices",
    "scca_comments",
    "scca_approval_events",
    "scca_signoffs",
    "scca_attachments",
    "scca_answers",
    "scca_interdependencies",
    "scca_recovery_values",
)


def _id(conn, table, code):
    assert table in {"permissions", "menus"}
    query = f"SELECT id FROM {table} WHERE code = :c"  # noqa: S608 (table from the set above)
    return conn.execute(sa.text(query), {"c": code}).scalar()


def _grant(conn, permission_id, holders_of):
    holder = _id(conn, "permissions", holders_of)
    if not (permission_id and holder):
        return
    roles = conn.execute(
        sa.text(
            "SELECT role_id FROM role_permissions WHERE permission_id = :h AND role_id NOT IN"
            " (SELECT role_id FROM role_permissions WHERE permission_id = :p)"
        ),
        {"h": holder, "p": permission_id},
    ).all()
    for (role_id,) in roles:
        conn.execute(
            sa.text("INSERT INTO role_permissions (role_id, permission_id) VALUES (:r, :p)"),
            {"r": role_id, "p": permission_id},
        )


def _set_lookup(conn, value_for):
    rows = conn.execute(
        sa.text("SELECT id, code, attrs FROM scca_list_items WHERE list = 'assessment_reason'")
    ).all()
    for row_id, code, attrs in rows:
        data = json.loads(attrs) if isinstance(attrs, str) else dict(attrs or {})
        value = value_for(code)
        if value is None:
            data.pop("lookup", None)
        else:
            data["lookup"] = value
        conn.execute(
            sa.text("UPDATE scca_list_items SET attrs = :a WHERE id = :i"),
            {"a": json.dumps(data), "i": row_id},
        )


def upgrade():
    conn = op.get_bind()

    # Clean start: the SCCAs go, the configuration stays.
    conn.execute(sa.text("DELETE FROM audit_events WHERE target_type = 'scca_assessments'"))
    conn.execute(sa.text("UPDATE scca_assessments SET renewal_of_id = NULL"))
    for table in ASSESSMENT_CHILDREN:
        conn.execute(sa.text(f"DELETE FROM {table}"))  # noqa: S608 (fixed names above)
    conn.execute(sa.text("DELETE FROM scca_assessments"))

    op.create_table(
        "applications",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("application_code", sa.String(length=32), nullable=False),
        sa.Column("application_name", sa.String(length=255), nullable=False),
        sa.Column("category", sa.String(length=32), nullable=True),
        sa.Column("rto_hours", sa.String(length=8), nullable=True),
        sa.Column("rpo", sa.String(length=8), nullable=True),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("is_active", sa.Boolean(), server_default="1", nullable=False),
        sa.Column("final_assessment_id", sa.Integer(), nullable=True),
        sa.Column("created_by_id", sa.Integer(), nullable=True),
        sa.Column("updated_by_id", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["created_by_id"], ["users.id"], name="fk_applications_created_by", ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(
            ["updated_by_id"], ["users.id"], name="fk_applications_updated_by", ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(
            ["final_assessment_id"],
            ["scca_assessments.id"],
            name="fk_applications_final_assessment",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("application_code", name="uq_applications_code"),
    )
    with op.batch_alter_table("applications") as batch:
        batch.create_index("ix_applications_application_name", ["application_name"])
        batch.create_index("ix_applications_category", ["category"])

    with op.batch_alter_table("scca_assessments") as batch:
        batch.add_column(sa.Column("application_id", sa.Integer(), nullable=True))
        batch.create_index("ix_scca_assessments_application_id", ["application_id"])
        batch.create_foreign_key(
            "fk_scca_assessments_application",
            "applications",
            ["application_id"],
            ["id"],
            ondelete="RESTRICT",
        )
    with op.batch_alter_table("scca_interdependencies") as batch:
        batch.add_column(sa.Column("application_id", sa.Integer(), nullable=True))
        batch.add_column(sa.Column("gaps_note", sa.Text(), nullable=True))
        batch.create_index("ix_scca_interdependencies_application_id", ["application_id"])
        batch.create_foreign_key(
            "fk_scca_interdependencies_application",
            "applications",
            ["application_id"],
            ["id"],
            ondelete="RESTRICT",
        )

    _set_lookup(conn, lambda code: code != "new_application")

    for code, description in PERMISSIONS.items():
        if not _id(conn, "permissions", code):
            conn.execute(
                sa.text(
                    "INSERT INTO permissions (code, module, description) VALUES (:c, 'scca', :d)"
                ),
                {"c": code, "d": description},
            )
    view = _id(conn, "permissions", "scca.application.view")
    manage = _id(conn, "permissions", "scca.application.manage")
    _grant(conn, view, "scca.config.manage")
    _grant(conn, manage, "scca.config.manage")
    _grant(conn, view, "scca.config.view")
    admin = _id(conn, "menus", "admin")
    if admin and not _id(conn, "menus", "admin.applications"):
        conn.execute(
            sa.text(
                "INSERT INTO menus (code, label, icon, route, parent_id, sort_order,"
                " permission_id, is_active) VALUES ('admin.applications', 'Applications',"
                " 'i-lucide-app-window', '/admin/applications', :pa, 46, :pe, 1)"
            ),
            {"pa": admin, "pe": view},
        )
    conn.execute(sa.text("UPDATE users SET permissions_version = permissions_version + 1"))


def downgrade():
    conn = op.get_bind()
    conn.execute(sa.text("DELETE FROM menus WHERE code = 'admin.applications'"))
    for code in PERMISSIONS:
        permission = _id(conn, "permissions", code)
        if permission:
            conn.execute(
                sa.text("DELETE FROM role_permissions WHERE permission_id = :p"), {"p": permission}
            )
            conn.execute(sa.text("DELETE FROM permissions WHERE id = :p"), {"p": permission})
    _set_lookup(conn, lambda code: None)

    with op.batch_alter_table("scca_interdependencies") as batch:
        batch.drop_constraint("fk_scca_interdependencies_application", type_="foreignkey")
        batch.drop_index("ix_scca_interdependencies_application_id")
        batch.drop_column("gaps_note")
        batch.drop_column("application_id")
    with op.batch_alter_table("scca_assessments") as batch:
        batch.drop_constraint("fk_scca_assessments_application", type_="foreignkey")
        batch.drop_index("ix_scca_assessments_application_id")
        batch.drop_column("application_id")
    op.drop_table("applications")
    conn.execute(sa.text("UPDATE users SET permissions_version = permissions_version + 1"))
