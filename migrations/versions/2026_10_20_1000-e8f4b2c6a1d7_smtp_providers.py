"""SMTP providers: several SMTP servers (Gmail, Resend, ...) and one active sender

`mail_settings` held one SMTP server. It becomes `smtp_providers`: each row has a name and a
kind (gmail, resend or custom), and `is_enabled` becomes `is_active`, of which at most one
row has. The existing row keeps its settings and password and stays the sender, named
"Gmail" when it points at smtp.gmail.com. An inactive "Resend" row is added, ready for its
API key. `email_outbox.provider_name` records which provider handled each email.

Revision ID: e8f4b2c6a1d7
Revises: d7e3a9b14c26
Create Date: 2026-10-20 10:00:00.000000

"""

import sqlalchemy as sa
from alembic import op

revision = "e8f4b2c6a1d7"
down_revision = "d7e3a9b14c26"
branch_labels = None
depends_on = None

KNOWN_HOSTS = {"smtp.gmail.com": ("gmail", "Gmail"), "smtp.resend.com": ("resend", "Resend")}


def upgrade():
    op.rename_table("mail_settings", "smtp_providers")
    with op.batch_alter_table("smtp_providers") as batch:
        batch.alter_column(
            "is_enabled",
            new_column_name="is_active",
            existing_type=sa.Boolean(),
            existing_nullable=False,
            server_default="0",
        )
        batch.add_column(sa.Column("name", sa.String(64), nullable=True))
        batch.add_column(sa.Column("kind", sa.String(16), nullable=False, server_default="custom"))
        batch.add_column(
            sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now())
        )

    conn = op.get_bind()
    rows = conn.execute(sa.text("SELECT id, host, is_active FROM smtp_providers ORDER BY id")).all()
    taken: set[str] = set()
    active_id = None
    for row_id, host, is_active in rows:
        kind, name = KNOWN_HOSTS.get((host or "").strip().lower(), ("custom", f"SMTP {row_id}"))
        if name in taken:
            name = f"{name} {row_id}"
        taken.add(name)
        if is_active and active_id is None:
            active_id = row_id
        conn.execute(
            sa.text("UPDATE smtp_providers SET name = :n, kind = :k, is_active = :a WHERE id = :i"),
            {"n": name, "k": kind, "a": row_id == active_id, "i": row_id},
        )
    if "Resend" not in taken:
        conn.execute(
            sa.text(
                "INSERT INTO smtp_providers (name, kind, host, port, security, username,"
                " from_address, from_name, is_active) VALUES ('Resend', 'resend',"
                " 'smtp.resend.com', 465, 'ssl', 'resend', 'noreply@bemlanja.com',"
                " 'BCM Tools', 0)"
            )
        )

    with op.batch_alter_table("smtp_providers") as batch:
        batch.alter_column("name", existing_type=sa.String(64), nullable=False)
        batch.create_unique_constraint("uq_smtp_providers_name", ["name"])

    op.add_column("email_outbox", sa.Column("provider_name", sa.String(64), nullable=True))


def downgrade():
    op.drop_column("email_outbox", "provider_name")

    # mail_settings held one row: keep the active provider (or the first one).
    conn = op.get_bind()
    keep = conn.execute(
        sa.text("SELECT id FROM smtp_providers ORDER BY is_active DESC, id LIMIT 1")
    ).scalar()
    if keep is not None:
        conn.execute(sa.text("DELETE FROM smtp_providers WHERE id <> :i"), {"i": keep})

    with op.batch_alter_table("smtp_providers") as batch:
        batch.drop_constraint("uq_smtp_providers_name", type_="unique")
        batch.drop_column("created_at")
        batch.drop_column("kind")
        batch.drop_column("name")
        batch.alter_column(
            "is_active",
            new_column_name="is_enabled",
            existing_type=sa.Boolean(),
            existing_nullable=False,
            server_default="1",
        )
    op.rename_table("smtp_providers", "mail_settings")
