"""local sign-in, RBAC with menus in the database, SMTP mail settings and outbox

Replaces Entra ID: users sign in with their email address and a password, roles and menus
live in the database, and email goes out over SMTP.

Existing users keep their row and every SCCA link. Their username becomes their email
address (lowercase) and they have no password yet: an Administrator sends each one a
set-password link (Administration > Users). Their current access is kept: everyone gets the
BCM User role, `BCM.Admin` holders also get BCM Admin, and alanalkalifa77@gmail.com, if
present, gets Administrator.

Revision ID: d7e3a9b14c26
Revises: c5d1f2a8b7e4
Create Date: 2026-10-19 21:00:00.000000

"""

import json

import sqlalchemy as sa
from alembic import op

revision = "d7e3a9b14c26"
down_revision = "c5d1f2a8b7e4"
branch_labels = None
depends_on = None

FIRST_ADMIN = "alanalkalifa77@gmail.com"

PERMISSIONS = [
    ("scca.access", "scca", "See the SCCA menu and open the SCCAs you take part in"),
    ("scca.create", "scca", "Create a new assessment"),
    ("scca.view_all", "scca", "Open and list every SCCA"),
    ("scca.report.download", "scca", "Download the PDF and Excel of final SCCAs"),
    ("admin.users.manage", "admin", "Create, edit, deactivate and unlock users"),
    ("admin.roles.manage", "admin", "Create roles and grant permissions"),
    ("admin.menus.manage", "admin", "Edit, reorder and hide menu items"),
    ("admin.settings.mail", "admin", "Edit the SMTP settings and send a test email"),
    ("admin.audit.view", "admin", "Read the sign-in, admin and email logs"),
]
ALL = [code for code, _, _ in PERMISSIONS]
ROLES = [
    ("administrator", "Administrator", "Full access, including Administration.", True, ALL),
    (
        "bcm_admin",
        "BCM Admin",
        "Works on every SCCA.",
        False,
        ["scca.access", "scca.create", "scca.view_all", "scca.report.download"],
    ),
    (
        "bcm_user",
        "BCM User",
        "Creates SCCAs and works on the ones they take part in.",
        False,
        ["scca.access", "scca.create", "scca.report.download"],
    ),
    ("viewer", "Viewer", "Opens the SCCAs they sign off; cannot create.", False, ["scca.access"]),
]
MENUS = [
    ("home", "Home", "i-lucide-house", "/", None, 10, None),
    ("scca", "SCCA", "i-lucide-shield-check", None, None, 20, None),
    ("scca.assessments", "Assessments", "i-lucide-list-checks", "/scca", "scca", 10, "scca.access"),
    ("scca.new", "New assessment", "i-lucide-file-plus", "/scca/new", "scca", 20, "scca.create"),
    ("admin", "Administration", "i-lucide-settings", None, None, 90, None),
    ("admin.users", "Users", "i-lucide-users", "/admin/users", "admin", 10, "admin.users.manage"),
    (
        "admin.roles",
        "Roles and permissions",
        "i-lucide-key-round",
        "/admin/roles",
        "admin",
        20,
        "admin.roles.manage",
    ),
    (
        "admin.menus",
        "Menus",
        "i-lucide-panel-left",
        "/admin/menus",
        "admin",
        30,
        "admin.menus.manage",
    ),
    (
        "admin.mail",
        "Email settings",
        "i-lucide-mail",
        "/admin/settings/email",
        "admin",
        40,
        "admin.settings.mail",
    ),
    (
        "admin.audit",
        "Audit log",
        "i-lucide-scroll-text",
        "/admin/audit",
        "admin",
        50,
        "admin.audit.view",
    ),
]


def _create_tables():
    op.create_table(
        "permissions",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("code", sa.String(64), nullable=False, unique=True),
        sa.Column("module", sa.String(32), nullable=False),
        sa.Column("description", sa.String(255), nullable=False),
    )
    op.create_table(
        "roles",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("code", sa.String(64), nullable=False, unique=True),
        sa.Column("name", sa.String(128), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("is_system", sa.Boolean(), nullable=False, server_default="0"),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
    )
    op.create_table(
        "role_permissions",
        sa.Column(
            "role_id", sa.Integer(), sa.ForeignKey("roles.id", ondelete="CASCADE"), primary_key=True
        ),
        sa.Column(
            "permission_id",
            sa.Integer(),
            sa.ForeignKey("permissions.id", ondelete="CASCADE"),
            primary_key=True,
        ),
    )
    op.create_table(
        "user_roles",
        sa.Column(
            "user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
        ),
        sa.Column(
            "role_id", sa.Integer(), sa.ForeignKey("roles.id", ondelete="CASCADE"), primary_key=True
        ),
        sa.Column("assigned_by_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
        sa.Column("assigned_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
    )
    op.create_table(
        "menus",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("code", sa.String(64), nullable=False, unique=True),
        sa.Column("label", sa.String(128), nullable=False),
        sa.Column("icon", sa.String(64), nullable=True),
        sa.Column("route", sa.String(255), nullable=True),
        sa.Column(
            "parent_id", sa.Integer(), sa.ForeignKey("menus.id", ondelete="CASCADE"), nullable=True
        ),
        sa.Column("sort_order", sa.Integer(), nullable=False, server_default="0"),
        sa.Column(
            "permission_id",
            sa.Integer(),
            sa.ForeignKey("permissions.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default="1"),
    )
    op.create_table(
        "audit_events",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("event", sa.String(64), nullable=False, index=True),
        sa.Column(
            "actor_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True
        ),
        sa.Column("username", sa.String(255), nullable=True),
        sa.Column("target_type", sa.String(32), nullable=True),
        sa.Column("target_id", sa.Integer(), nullable=True),
        sa.Column("detail", sa.JSON(), nullable=True),
        sa.Column("ip", sa.String(64), nullable=True),
        sa.Column("user_agent", sa.String(255), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(), nullable=False, server_default=sa.func.now(), index=True
        ),
    )
    op.create_table(
        "password_history",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "user_id",
            sa.Integer(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
        sa.Column("password_hash", sa.String(255), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
    )
    op.create_table(
        "password_reset_tokens",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "user_id",
            sa.Integer(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
        sa.Column("token_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("expires_at", sa.DateTime(), nullable=False),
        sa.Column("used_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
    )
    op.create_table(
        "mail_settings",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("host", sa.String(255), nullable=False),
        sa.Column("port", sa.Integer(), nullable=False),
        sa.Column("security", sa.String(16), nullable=False),
        sa.Column("username", sa.String(255), nullable=True),
        sa.Column("password_encrypted", sa.Text(), nullable=True),
        sa.Column("from_address", sa.String(255), nullable=False),
        sa.Column("from_name", sa.String(255), nullable=True),
        sa.Column("is_enabled", sa.Boolean(), nullable=False, server_default="1"),
        sa.Column(
            "updated_by_id",
            sa.Integer(),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
    )
    op.create_table(
        "email_outbox",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("to", sa.JSON(), nullable=False),
        sa.Column("reply_to", sa.String(255), nullable=True),
        sa.Column("subject", sa.String(255), nullable=False),
        sa.Column("html_body", sa.Text(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False, index=True),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("related_type", sa.String(32), nullable=True),
        sa.Column("related_id", sa.Integer(), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(), nullable=False, server_default=sa.func.now(), index=True
        ),
        sa.Column("sent_at", sa.DateTime(), nullable=True),
    )


def _seed(conn):
    perm_ids = {}
    for code, module, description in PERMISSIONS:
        conn.execute(
            sa.text("INSERT INTO permissions (code, module, description) VALUES (:c, :m, :d)"),
            {"c": code, "m": module, "d": description},
        )
        perm_ids[code] = conn.execute(
            sa.text("SELECT id FROM permissions WHERE code = :c"), {"c": code}
        ).scalar_one()
    role_ids = {}
    for code, name, description, system, codes in ROLES:
        conn.execute(
            sa.text(
                "INSERT INTO roles (code, name, description, is_system) VALUES (:c, :n, :d, :s)"
            ),
            {"c": code, "n": name, "d": description, "s": system},
        )
        role_ids[code] = conn.execute(
            sa.text("SELECT id FROM roles WHERE code = :c"), {"c": code}
        ).scalar_one()
        for perm in codes:
            conn.execute(
                sa.text("INSERT INTO role_permissions (role_id, permission_id) VALUES (:r, :p)"),
                {"r": role_ids[code], "p": perm_ids[perm]},
            )
    menu_ids = {}
    for code, label, icon, route, parent, order, perm in MENUS:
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
                "pa": menu_ids.get(parent),
                "o": order,
                "pe": perm_ids.get(perm),
            },
        )
        menu_ids[code] = conn.execute(
            sa.text("SELECT id FROM menus WHERE code = :c"), {"c": code}
        ).scalar_one()
    conn.execute(
        sa.text(
            "INSERT INTO mail_settings (host, port, security, username, from_address, from_name,"
            " is_enabled) VALUES ('smtp.gmail.com', 587, 'starttls', :u, :u, 'BCM Tools', 1)"
        ),
        {"u": FIRST_ADMIN},
    )
    return role_ids


def _migrate_users(conn, role_ids):
    rows = conn.execute(
        sa.text("SELECT id, email, user_principal_name, roles FROM users ORDER BY id")
    ).all()
    taken = set()
    for user_id, email, upn, roles in rows:
        username = (email or upn or f"user-{user_id}").strip().lower()
        if username in taken:
            username = f"{username}#{user_id}"
        taken.add(username)
        conn.execute(
            sa.text("UPDATE users SET username = :u WHERE id = :id"), {"u": username, "id": user_id}
        )
        held = json.loads(roles) if isinstance(roles, str) else (roles or [])
        grant = ["bcm_user"]
        if "BCM.Admin" in held:
            grant.append("bcm_admin")
        if username == FIRST_ADMIN:
            grant.append("administrator")
        for code in grant:
            conn.execute(
                sa.text("INSERT INTO user_roles (user_id, role_id) VALUES (:u, :r)"),
                {"u": user_id, "r": role_ids[code]},
            )


def upgrade():
    _create_tables()
    with op.batch_alter_table("users") as batch:
        batch.add_column(sa.Column("username", sa.String(255), nullable=True))
        batch.add_column(sa.Column("password_hash", sa.String(255), nullable=True))
        batch.add_column(
            sa.Column("auth_provider", sa.String(16), nullable=False, server_default="local")
        )
        batch.add_column(sa.Column("is_active", sa.Boolean(), nullable=False, server_default="1"))
        batch.add_column(
            sa.Column("must_change_password", sa.Boolean(), nullable=False, server_default="1")
        )
        batch.add_column(
            sa.Column("failed_login_count", sa.Integer(), nullable=False, server_default="0")
        )
        batch.add_column(sa.Column("locked_until", sa.DateTime(), nullable=True))
        batch.add_column(sa.Column("password_changed_at", sa.DateTime(), nullable=True))
        batch.add_column(
            sa.Column("permissions_version", sa.Integer(), nullable=False, server_default="1")
        )

    conn = op.get_bind()
    role_ids = _seed(conn)
    _migrate_users(conn, role_ids)

    with op.batch_alter_table("users") as batch:
        batch.alter_column("username", existing_type=sa.String(255), nullable=False)
        batch.create_unique_constraint("uq_users_username", ["username"])
        batch.drop_column("entra_oid")
        batch.drop_column("tenant_id")
        batch.drop_column("roles")
        batch.drop_column("graph_profile")


def downgrade():
    with op.batch_alter_table("users") as batch:
        batch.add_column(sa.Column("graph_profile", sa.JSON(), nullable=True))
        batch.add_column(sa.Column("roles", sa.JSON(), nullable=True))
        batch.add_column(sa.Column("tenant_id", sa.String(36), nullable=True))
        batch.add_column(sa.Column("entra_oid", sa.String(36), nullable=True))
        batch.drop_constraint("uq_users_username", type_="unique")
        for column in (
            "permissions_version",
            "password_changed_at",
            "locked_until",
            "failed_login_count",
            "must_change_password",
            "is_active",
            "auth_provider",
            "password_hash",
            "username",
        ):
            batch.drop_column(column)
    for table in (
        "email_outbox",
        "mail_settings",
        "password_reset_tokens",
        "password_history",
        "audit_events",
        "menus",
        "user_roles",
        "role_permissions",
        "roles",
        "permissions",
    ):
        op.drop_table(table)
