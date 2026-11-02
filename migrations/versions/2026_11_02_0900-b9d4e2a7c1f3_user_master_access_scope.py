"""User master HR fields, application directorate, SCCA access scope rules

- `users` gets the HR employee layout: directorate, sub-directorate, group, division,
  organization level, city, province and the direct supervisor (NIP, name, email, and a link
  when that NIP is a user). NIP (`employee_id`) becomes unique; empty values become NULL and a
  repeated NIP is kept on the oldest account only.
- `applications.directorate`: the application owner's directorate, set when an SCCA becomes
  final (BCM can edit it). Access scope rules open an application to its directorate.
- `scca_access_rules`, seeded with the default rule: D-1 and D-2 start Annual reviews and System
  changes for their own directorate's applications and can generate annual reviews; a
  generated annual review's contributor is a D-2.
- `scca_settings.escalate_to_supervisor` (on): an escalation also emails the waiting approver's
  direct supervisor.

Revision ID: b9d4e2a7c1f3
Revises: c7e1f9a3b5d2
Create Date: 2026-11-02 09:00:00.000000

"""


import sqlalchemy as sa
from alembic import op

revision = "b9d4e2a7c1f3"
down_revision = "c7e1f9a3b5d2"
branch_labels = None
depends_on = None

USER_COLUMNS = (
    ("directorate", sa.String(255)),
    ("sub_directorate", sa.String(255)),
    ("org_group", sa.String(255)),
    ("division", sa.String(255)),
    ("org_level", sa.String(16)),
    ("city", sa.String(128)),
    ("province", sa.String(128)),
    ("supervisor_nip", sa.String(64)),
    ("supervisor_name", sa.String(255)),
    ("supervisor_email", sa.String(255)),
)


def upgrade():
    conn = op.get_bind()
    with op.batch_alter_table("users") as batch:
        for name, type_ in USER_COLUMNS:
            batch.add_column(sa.Column(name, type_, nullable=True))
        batch.add_column(sa.Column("supervisor_id", sa.Integer(), nullable=True))
        batch.create_foreign_key(
            "fk_users_supervisor", "users", ["supervisor_id"], ["id"], ondelete="SET NULL"
        )
        batch.create_index("ix_users_directorate", ["directorate"])
        batch.create_index("ix_users_division", ["division"])
        batch.create_index("ix_users_org_level", ["org_level"])

    # NIP unique: blank → NULL, and a NIP used twice stays on the oldest account only.
    conn.execute(sa.text("UPDATE users SET employee_id = NULL WHERE TRIM(employee_id) = ''"))
    seen = set()
    for user_id, nip in conn.execute(
        sa.text("SELECT id, employee_id FROM users WHERE employee_id IS NOT NULL ORDER BY id")
    ).all():
        key = nip.strip()
        if key in seen:
            conn.execute(
                sa.text("UPDATE users SET employee_id = NULL WHERE id = :id"), {"id": user_id}
            )
        seen.add(key)
    with op.batch_alter_table("users") as batch:
        batch.create_unique_constraint("uq_users_employee_id", ["employee_id"])

    with op.batch_alter_table("applications") as batch:
        batch.add_column(sa.Column("directorate", sa.String(255), nullable=True))
        batch.create_index("ix_applications_directorate", ["directorate"])

    with op.batch_alter_table("scca_settings") as batch:
        batch.add_column(
            sa.Column(
                "escalate_to_supervisor", sa.Boolean(), nullable=False, server_default="1"
            )
        )

    rules = op.create_table(
        "scca_access_rules",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("levels", sa.JSON(), nullable=False),
        sa.Column("directorates", sa.JSON(), nullable=False),
        sa.Column("reasons", sa.JSON(), nullable=False),
        sa.Column("categories", sa.JSON(), nullable=False),
        sa.Column("renewal_statuses", sa.JSON(), nullable=False),
        sa.Column("can_generate", sa.Boolean(), nullable=False, server_default="0"),
        sa.Column("contributor_levels", sa.JSON(), nullable=False),
        sa.Column("user_ids", sa.JSON(), nullable=False),
        sa.Column("valid_from", sa.Date(), nullable=True),
        sa.Column("valid_until", sa.Date(), nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default="1"),
        sa.Column("sort_order", sa.Integer(), nullable=False, server_default="0"),
        sa.Column(
            "updated_by_id",
            sa.Integer(),
            sa.ForeignKey("users.id", name="fk_scca_access_rules_updated_by", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("created_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
    )
    op.bulk_insert(
        rules,
        [
            {
                "name": "Directorate heads",
                "levels": ["D-1", "D-2"],
                "directorates": [],
                "reasons": ["annual_review", "system_change"],
                "categories": [],
                "renewal_statuses": [],
                "can_generate": True,
                "contributor_levels": ["D-2"],
                "user_ids": [],
                "is_active": True,
                "sort_order": 0,
            }
        ],
    )


def downgrade():
    op.drop_table("scca_access_rules")
    with op.batch_alter_table("scca_settings") as batch:
        batch.drop_column("escalate_to_supervisor")
    with op.batch_alter_table("applications") as batch:
        batch.drop_index("ix_applications_directorate")
        batch.drop_column("directorate")
    with op.batch_alter_table("users") as batch:
        batch.drop_constraint("uq_users_employee_id", type_="unique")
        batch.drop_index("ix_users_org_level")
        batch.drop_index("ix_users_division")
        batch.drop_index("ix_users_directorate")
        batch.drop_constraint("fk_users_supervisor", type_="foreignkey")
        batch.drop_column("supervisor_id")
        for name, _type in reversed(USER_COLUMNS):
            batch.drop_column(name)
