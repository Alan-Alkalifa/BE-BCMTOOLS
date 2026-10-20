"""SCCA configuration versions: choice lists, sign-off steps, rating notes, numeric bands

- `scca_formula_versions` gets a status (draft, active, retired) instead of `is_active`, who
  requested and published it, notes, the renewal period (24 months) and the version it was
  copied from.
- New tables: `scca_list_items` (the choice lists), `scca_signoff_steps` (approval order,
  mandatory, signer mode, who can sign, Excel box), `scca_step_signers` (live default and fixed
  signers), `scca_rating_notes` (the workbook notes under the questions).
- `scca_recovery_standards` stores its bands as numbers too; `scca_signoffs` gets `skipped`.
- Every existing version gets the V4.2 lists, steps and notes from
  `migrations/data/scca_config_v4_2.json`; nothing changes for users.
- A V4.3 draft is prepared as a copy of the active version with the decided sign-off
  defaults (default signers for BCM Reviewer, Enterprise Architecture and Service Level Mgt.;
  a fixed signer for BCM acknowledgement). An admin sets the signers and publishes it.
- Permissions `scca.config.view`, `scca.config.manage`, `scca.config.publish` and the menu
  Administration > SCCA configuration.

Revision ID: 9d4b7e2a6c13
Revises: 6c2e8a4f0b91
Create Date: 2026-10-21 09:00:00.000000

"""

import json
from pathlib import Path

import sqlalchemy as sa
from alembic import op

revision = "9d4b7e2a6c13"
down_revision = "6c2e8a4f0b91"
branch_labels = None
depends_on = None

DATA = json.loads(
    (Path(__file__).resolve().parents[1] / "data" / "scca_config_v4_2.json").read_text("utf-8")
)
NEW_PERMISSIONS = [
    (
        "scca.config.view",
        "Read the SCCA configuration: lists, questions, guides, sign-off steps, formula",
    ),
    ("scca.config.manage", "Edit the draft SCCA configuration version and request its publish"),
    (
        "scca.config.publish",
        "Approve the publish of a SCCA configuration version requested by someone else",
    ),
]
GRANTS = {
    "administrator": ("scca.config.view", "scca.config.manage", "scca.config.publish"),
    "bcm_admin": ("scca.config.view", "scca.config.manage", "scca.config.publish"),
    "bcm_management": ("scca.config.view",),
}
# Formula tables copied into the V4.3 draft: table, columns besides id and the version FK.
COPIED = {
    "scca_weights": ("scope", "key", "weight"),
    "scca_level_thresholds": ("kind", "level", "min_score"),
    "scca_category_matrix": ("cia_level", "poloss_level", "category"),
    "scca_recovery_standards": (
        "category",
        "sort_order",
        "mtd",
        "rto",
        "uptime",
        "mtd_from_h",
        "mtd_to_h",
        "rto_from_h",
        "rto_to_h",
        "uptime_min_pct",
    ),
    "scca_list_items": ("list", "code", "label", "report_text", "sort_order", "active", "attrs"),
    "scca_signoff_steps": (
        "code",
        "sort_order",
        "title",
        "short",
        "mandatory",
        "signer_mode",
        "signer_roles",
        "excel_box",
        "comments_all_tabs",
    ),
    "scca_rating_notes": ("kind", "sort_order", "params"),
}


def _id(conn, table, code):
    assert table in {"permissions", "roles", "menus"}
    query = f"SELECT id FROM {table} WHERE code = :c"  # noqa: S608 (table from the set above)
    return conn.execute(sa.text(query), {"c": code}).scalar()


def _schema():
    with op.batch_alter_table("scca_formula_versions") as batch:
        batch.add_column(sa.Column("status", sa.String(10), nullable=False, server_default="draft"))
        batch.add_column(sa.Column("notes", sa.Text(), nullable=True))
        batch.add_column(
            sa.Column("renewal_months", sa.SmallInteger(), nullable=False, server_default="24")
        )
        batch.add_column(sa.Column("based_on_id", sa.Integer(), nullable=True))
        batch.add_column(sa.Column("created_by_id", sa.Integer(), nullable=True))
        batch.add_column(sa.Column("requested_by_id", sa.Integer(), nullable=True))
        batch.add_column(sa.Column("requested_at", sa.DateTime(), nullable=True))
        batch.add_column(sa.Column("published_by_id", sa.Integer(), nullable=True))
        batch.add_column(sa.Column("published_at", sa.DateTime(), nullable=True))
        batch.create_index("ix_scca_formula_versions_status", ["status"])
        batch.create_foreign_key(
            "fk_scca_versions_based_on",
            "scca_formula_versions",
            ["based_on_id"],
            ["id"],
            ondelete="SET NULL",
        )
        for column in ("created_by_id", "requested_by_id", "published_by_id"):
            batch.create_foreign_key(
                f"fk_scca_versions_{column[:-3]}", "users", [column], ["id"], ondelete="SET NULL"
            )

    with op.batch_alter_table("scca_recovery_standards") as batch:
        for column in ("mtd_from_h", "mtd_to_h", "rto_from_h", "rto_to_h"):
            batch.add_column(sa.Column(column, sa.Numeric(8, 2), nullable=True))
        batch.add_column(sa.Column("uptime_min_pct", sa.Numeric(6, 3), nullable=True))

    with op.batch_alter_table("scca_signoffs") as batch:
        batch.add_column(sa.Column("skipped", sa.Boolean(), nullable=False, server_default="0"))

    op.create_table(
        "scca_list_items",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "formula_version_id",
            sa.Integer(),
            sa.ForeignKey(
                "scca_formula_versions.id", name="fk_scca_list_items_version", ondelete="CASCADE"
            ),
            nullable=False,
        ),
        sa.Column("list", sa.String(32), nullable=False),
        sa.Column("code", sa.String(64), nullable=False),
        sa.Column("label", sa.String(255), nullable=False),
        sa.Column("report_text", sa.String(255), nullable=True),
        sa.Column("sort_order", sa.Integer(), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False, server_default="1"),
        sa.Column("attrs", sa.JSON(), nullable=False),
        sa.UniqueConstraint("formula_version_id", "list", "code"),
    )
    op.create_table(
        "scca_signoff_steps",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "formula_version_id",
            sa.Integer(),
            sa.ForeignKey(
                "scca_formula_versions.id", name="fk_scca_signoff_steps_version", ondelete="CASCADE"
            ),
            nullable=False,
        ),
        sa.Column("code", sa.String(40), nullable=False),
        sa.Column("sort_order", sa.Integer(), nullable=False),
        sa.Column("title", sa.String(255), nullable=False),
        sa.Column("short", sa.String(64), nullable=False),
        sa.Column("mandatory", sa.Boolean(), nullable=False, server_default="1"),
        sa.Column("signer_mode", sa.String(10), nullable=False, server_default="chosen"),
        sa.Column("signer_roles", sa.JSON(), nullable=False),
        sa.Column("excel_box", sa.SmallInteger(), nullable=True),
        sa.Column("comments_all_tabs", sa.Boolean(), nullable=False, server_default="0"),
        sa.UniqueConstraint("formula_version_id", "code"),
    )
    op.create_table(
        "scca_step_signers",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("step_code", sa.String(40), nullable=False, unique=True),
        sa.Column(
            "user_id",
            sa.Integer(),
            sa.ForeignKey("users.id", name="fk_scca_step_signers_user", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "updated_by_id",
            sa.Integer(),
            sa.ForeignKey("users.id", name="fk_scca_step_signers_updated_by", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("updated_at", sa.DateTime(), nullable=True),
    )
    op.create_table(
        "scca_rating_notes",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "formula_version_id",
            sa.Integer(),
            sa.ForeignKey(
                "scca_formula_versions.id", name="fk_scca_rating_notes_version", ondelete="CASCADE"
            ),
            nullable=False,
        ),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("sort_order", sa.Integer(), nullable=False),
        sa.Column("params", sa.JSON(), nullable=False),
    )


def _seed_version(conn, version_id):
    lists = sa.table(
        "scca_list_items",
        *(sa.column(c) for c in ("formula_version_id", "list", "code", "label", "report_text")),
        sa.column("sort_order", sa.Integer),
        sa.column("active", sa.Boolean),
        sa.column("attrs", sa.JSON),
    )
    steps = sa.table(
        "scca_signoff_steps",
        *(sa.column(c) for c in ("formula_version_id", "code", "title", "short", "signer_mode")),
        sa.column("sort_order", sa.Integer),
        sa.column("mandatory", sa.Boolean),
        sa.column("signer_roles", sa.JSON),
        sa.column("excel_box", sa.SmallInteger),
        sa.column("comments_all_tabs", sa.Boolean),
    )
    notes = sa.table(
        "scca_rating_notes",
        sa.column("formula_version_id"),
        sa.column("kind"),
        sa.column("sort_order", sa.Integer),
        sa.column("params", sa.JSON),
    )
    conn.execute(
        lists.insert(),
        [
            {
                "formula_version_id": version_id,
                "list": name,
                "code": item["code"],
                "label": item["label"],
                "report_text": item["report_text"],
                "sort_order": index,
                "active": True,
                "attrs": item["attrs"],
            }
            for name, items in DATA["lists"].items()
            for index, item in enumerate(items)
        ],
    )
    conn.execute(
        steps.insert(),
        [
            {
                "formula_version_id": version_id,
                "code": step["code"],
                "title": step["title"],
                "short": step["short"],
                "signer_mode": "chosen",
                "sort_order": index,
                "mandatory": True,
                "signer_roles": [],
                "excel_box": step.get("excel_box"),
                "comments_all_tabs": bool(step.get("comments_all_tabs")),
            }
            for index, step in enumerate(DATA["steps"])
        ],
    )
    conn.execute(
        notes.insert(),
        [
            {
                "formula_version_id": version_id,
                "kind": note["kind"],
                "sort_order": index,
                "params": note["params"],
            }
            for index, note in enumerate(DATA["notes"])
        ],
    )
    for category, bands in DATA["recovery_standards"].items():
        conn.execute(
            sa.text(
                "UPDATE scca_recovery_standards SET mtd_from_h = :mf, mtd_to_h = :mt,"
                " rto_from_h = :rf, rto_to_h = :rt, uptime_min_pct = :u"
                " WHERE formula_version_id = :v AND category = :c"
            ),
            {
                "mf": bands["mtd_from_h"],
                "mt": bands["mtd_to_h"],
                "rf": bands["rto_from_h"],
                "rt": bands["rto_to_h"],
                "u": bands["uptime_min_pct"],
                "v": version_id,
                "c": category,
            },
        )


def _copy(conn, table, columns, source_id, target_id, parent="formula_version_id"):
    assert table in COPIED or table in {"scca_questions", "scca_question_options"}
    quote = conn.dialect.identifier_preparer.quote  # "key" is reserved in MariaDB
    names = ", ".join(quote(column) for column in columns)
    conn.execute(
        sa.text(
            f"INSERT INTO {table} ({parent}, {names})"  # noqa: S608 (names from COPIED)
            f" SELECT :t, {names} FROM {table} WHERE {parent} = :s"
        ),
        {"t": target_id, "s": source_id},
    )


def _prepare_v43(conn, active_id):
    """A V4.3 draft: a copy of the active version with the decided sign-off defaults."""
    code = DATA.get("next_version", "V4.3")
    if conn.execute(
        sa.text("SELECT 1 FROM scca_formula_versions WHERE code = :c"), {"c": code}
    ).scalar():
        return
    source = conn.execute(
        sa.text("SELECT name FROM scca_formula_versions WHERE id = :i"), {"i": active_id}
    ).scalar()
    conn.execute(
        sa.text(
            "INSERT INTO scca_formula_versions (code, name, status, renewal_months, based_on_id,"
            " notes) VALUES (:c, :n, 'draft', 24, :b, :o)"
        ),
        {
            "c": code,
            "n": (source or "SCCA Tools").replace("V4.2", code),
            "b": active_id,
            "o": "Prepared with the decided sign-off defaults. Set the default and fixed"
            " signers in Administration > SCCA settings, then publish.",
        },
    )
    draft_id = conn.execute(
        sa.text("SELECT id FROM scca_formula_versions WHERE code = :c"), {"c": code}
    ).scalar()
    questions = conn.execute(
        sa.text(
            "SELECT id, dimension, code, sort_order, component, label, question"
            " FROM scca_questions WHERE formula_version_id = :v ORDER BY sort_order"
        ),
        {"v": active_id},
    ).all()
    for q in questions:
        conn.execute(
            sa.text(
                "INSERT INTO scca_questions (formula_version_id, dimension, code, sort_order,"
                " component, label, question) VALUES (:v, :d, :c, :s, :co, :l, :q)"
            ),
            {
                "v": draft_id,
                "d": q.dimension,
                "c": q.code,
                "s": q.sort_order,
                "co": q.component,
                "l": q.label,
                "q": q.question,
            },
        )
        new_id = conn.execute(
            sa.text("SELECT id FROM scca_questions WHERE formula_version_id = :v AND code = :c"),
            {"v": draft_id, "c": q.code},
        ).scalar()
        _copy(
            conn,
            "scca_question_options",
            ("rating", "label", "guidance"),
            q.id,
            new_id,
            parent="question_id",
        )
    for table, columns in COPIED.items():
        _copy(conn, table, columns, active_id, draft_id)
    for step, changes in DATA["v4_3_steps"].items():
        conn.execute(
            sa.text(
                "UPDATE scca_signoff_steps SET signer_mode = :m, signer_roles = :r"
                " WHERE formula_version_id = :v AND code = :c"
            ),
            {
                "m": changes["signer_mode"],
                "r": json.dumps(changes.get("signer_roles", [])),
                "v": draft_id,
                "c": step,
            },
        )


def _access(conn):
    for code, description in NEW_PERMISSIONS:
        if not _id(conn, "permissions", code):
            conn.execute(
                sa.text(
                    "INSERT INTO permissions (code, module, description) VALUES (:c, 'scca', :d)"
                ),
                {"c": code, "d": description},
            )
    for role, codes in GRANTS.items():
        role_id = _id(conn, "roles", role)
        if not role_id:
            continue
        for code in codes:
            perm_id = _id(conn, "permissions", code)
            exists = conn.execute(
                sa.text("SELECT 1 FROM role_permissions WHERE role_id = :r AND permission_id = :p"),
                {"r": role_id, "p": perm_id},
            ).scalar()
            if not exists:
                conn.execute(
                    sa.text(
                        "INSERT INTO role_permissions (role_id, permission_id) VALUES (:r, :p)"
                    ),
                    {"r": role_id, "p": perm_id},
                )
    if not _id(conn, "menus", "admin.scca_config") and _id(conn, "menus", "admin"):
        conn.execute(
            sa.text(
                "INSERT INTO menus (code, label, icon, route, parent_id, sort_order, permission_id,"
                " is_active) VALUES ('admin.scca_config', 'SCCA configuration', 'i-lucide-file-cog',"
                " '/admin/scca-config', :pa, 47, :pe, 1)"
            ),
            {"pa": _id(conn, "menus", "admin"), "pe": _id(conn, "permissions", "scca.config.view")},
        )
    conn.execute(sa.text("UPDATE users SET permissions_version = permissions_version + 1"))


def upgrade():
    _schema()
    conn = op.get_bind()
    conn.execute(
        sa.text(
            "UPDATE scca_formula_versions SET status = CASE WHEN is_active THEN 'active'"
            " ELSE 'retired' END"
        )
    )
    with op.batch_alter_table("scca_formula_versions") as batch:
        batch.drop_column("is_active")
    for (version_id,) in conn.execute(sa.text("SELECT id FROM scca_formula_versions")).all():
        _seed_version(conn, version_id)
    active_id = conn.execute(
        sa.text("SELECT id FROM scca_formula_versions WHERE status = 'active' ORDER BY id DESC")
    ).scalar()
    if active_id:
        _prepare_v43(conn, active_id)
    _access(conn)


def downgrade():
    conn = op.get_bind()
    conn.execute(sa.text("DELETE FROM menus WHERE code = 'admin.scca_config'"))
    for code, _description in NEW_PERMISSIONS:
        perm_id = _id(conn, "permissions", code)
        if perm_id:
            conn.execute(
                sa.text("DELETE FROM role_permissions WHERE permission_id = :p"), {"p": perm_id}
            )
            conn.execute(sa.text("DELETE FROM permissions WHERE id = :p"), {"p": perm_id})
    conn.execute(sa.text("UPDATE users SET permissions_version = permissions_version + 1"))

    # Drafts (never used by an SCCA) go; the active version stays the active one.
    drafts = [
        row.id
        for row in conn.execute(
            sa.text("SELECT id FROM scca_formula_versions WHERE status = 'draft'")
        ).all()
    ]
    for draft_id in drafts:
        conn.execute(
            sa.text(
                "DELETE FROM scca_question_options WHERE question_id IN"
                " (SELECT id FROM scca_questions WHERE formula_version_id = :v)"
            ),
            {"v": draft_id},
        )
        for table in ("scca_questions", *COPIED):
            conn.execute(
                sa.text(f"DELETE FROM {table} WHERE formula_version_id = :v"),  # noqa: S608
                {"v": draft_id},
            )
        conn.execute(sa.text("DELETE FROM scca_formula_versions WHERE id = :v"), {"v": draft_id})

    op.drop_table("scca_rating_notes")
    op.drop_table("scca_step_signers")
    op.drop_table("scca_signoff_steps")
    op.drop_table("scca_list_items")
    with op.batch_alter_table("scca_signoffs") as batch:
        batch.drop_column("skipped")
    with op.batch_alter_table("scca_recovery_standards") as batch:
        for column in ("mtd_from_h", "mtd_to_h", "rto_from_h", "rto_to_h", "uptime_min_pct"):
            batch.drop_column(column)
    with op.batch_alter_table("scca_formula_versions") as batch:
        batch.add_column(sa.Column("is_active", sa.Boolean(), nullable=False, server_default="0"))
    conn.execute(
        sa.text(
            "UPDATE scca_formula_versions SET is_active = CASE WHEN status = 'active' THEN 1"
            " ELSE 0 END"
        )
    )
    with op.batch_alter_table("scca_formula_versions") as batch:
        for column in ("created_by_id", "requested_by_id", "published_by_id"):
            batch.drop_constraint(f"fk_scca_versions_{column[:-3]}", type_="foreignkey")
        batch.drop_constraint("fk_scca_versions_based_on", type_="foreignkey")
        batch.drop_index("ix_scca_formula_versions_status")
        for column in (
            "published_at",
            "published_by_id",
            "requested_at",
            "requested_by_id",
            "created_by_id",
            "based_on_id",
            "renewal_months",
            "notes",
            "status",
        ):
            batch.drop_column(column)
