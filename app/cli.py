"""`flask` commands for operators: RBAC sync, admin accounts, SMTP settings, key rotation,
and the SCCA reminder run."""

from __future__ import annotations

import click
from flask import Flask

from .extensions import db
from .models import SmtpProvider
from .services.admin import mail, rbac, secrets
from .services.auth import users


def register_commands(app: Flask) -> None:
    app.cli.add_command(rbac_group)
    app.cli.add_command(users_group)
    app.cli.add_command(mail_group)
    app.cli.add_command(settings_group)
    app.cli.add_command(scca_group)
    app.cli.add_command(ra_group)


@click.group("rbac", help="Roles, permissions and menus.")
def rbac_group():
    pass


@rbac_group.command("sync", help="Add missing permissions, system roles and menus.")
def rbac_sync():
    added = rbac.sync()
    click.echo(", ".join(f"{count} {kind} added" for kind, count in added.items()))


@click.group("users", help="Accounts.")
def users_group():
    pass


@users_group.command("create-admin", help="Make EMAIL an Administrator (creating the account).")
@click.argument("email")
@click.option("--name", default=None, help="Display name for a new account.")
def users_create_admin(email: str, name: str | None):
    user, password = users.bootstrap_admin(email, name)
    click.echo(f"{user.username} is an Administrator.")
    if password:
        click.echo(f"Temporary password (change it at first sign-in): {password}")


@users_group.command("set-password", help="Set a temporary password for EMAIL.")
@click.argument("email")
@click.password_option()
def users_set_password(email: str, password: str):
    user = users.get_by_username(email)
    if user is None:
        raise click.ClickException(f"No user {email}.")
    users.set_password(user, password, temporary=True)
    db.session.commit()
    click.echo(f"Password set for {user.username}; they must change it at the next sign-in.")


@click.group("mail", help="SMTP email: providers, test and retry.")
def mail_group():
    pass


KNOWN_HOSTS = {"smtp.gmail.com": ("gmail", "Gmail"), "smtp.resend.com": ("resend", "Resend")}


@mail_group.command(
    "set-smtp",
    help="Add or update an SMTP provider (matched by name); prompts for the password or API key.",
)
@click.option("--name", default=None, help="Defaults to Gmail / Resend / the host.")
@click.option("--host", default="smtp.gmail.com", show_default=True)
@click.option("--port", default=587, show_default=True, type=int)
@click.option(
    "--security",
    default="starttls",
    show_default=True,
    type=click.Choice(["starttls", "ssl", "none"]),
)
@click.option(
    "--username", required=True, help="SMTP user: the Gmail address, or 'resend' for Resend."
)
@click.option("--from-address", default=None, help="Defaults to the username.")
@click.option("--from-name", default="BCM Tools", show_default=True)
@click.option("--activate/--no-activate", default=True, show_default=True, help="Send through it.")
@click.password_option(
    "--password", prompt="SMTP password (app password or API key)", confirmation_prompt=False
)
def mail_set_smtp(
    name, host, port, security, username, from_address, from_name, activate, password
):
    kind, default_name = KNOWN_HOSTS.get(host.strip().lower(), ("custom", host))
    name = name or default_name
    row = db.session.scalars(db.select(SmtpProvider).filter_by(name=name)).first()
    from_address = from_address or (username if "@" in username else None)
    if from_address is None:
        raise click.UsageError("Give --from-address (an address on your verified domain).")
    row = mail.save_provider(
        row,
        {
            "name": name,
            "kind": kind,
            "host": host,
            "port": port,
            "security": security,
            "username": username,
            "from_address": from_address,
            "from_name": from_name,
        },
        None,
        password,
    )
    if activate:
        mail.activate(row, None)
    db.session.commit()
    state = "active" if row.is_active else "saved, not active"
    click.echo(f"{name}: {username} via {host}:{port} ({security}), {state}. Password encrypted.")


@mail_group.command("list", help="Show the SMTP providers; * marks the active one.")
def mail_list():
    rows = mail.providers()
    if not rows:
        click.echo("No SMTP providers.")
    for row in rows:
        mark = "*" if row.is_active else " "
        key = "password set" if row.password_encrypted else "no password"
        click.echo(
            f"{mark} {row.name} [{row.kind}] {row.host}:{row.port} {row.security},"
            f" from {row.from_address}, {key}"
        )


@mail_group.command("use", help="Send every email through the provider called NAME.")
@click.argument("name")
def mail_use(name: str):
    row = db.session.scalars(db.select(SmtpProvider).filter_by(name=name)).first()
    if row is None:
        raise click.ClickException(f"No SMTP provider {name!r}. See `flask mail list`.")
    try:
        mail.activate(row, None)
    except Exception as error:  # noqa: BLE001 (Conflict: no password yet)
        raise click.ClickException(getattr(error, "description", str(error))) from error
    db.session.commit()
    click.echo(f"Emails now go through {name}.")


@mail_group.command("test", help="Send a test email to TO through the active provider.")
@click.argument("to")
@click.option("--provider", "name", default=None, help="Use this provider instead (by name).")
def mail_test(to: str, name: str | None):
    provider = None
    if name:
        provider = db.session.scalars(db.select(SmtpProvider).filter_by(name=name)).first()
        if provider is None:
            raise click.ClickException(f"No SMTP provider {name!r}. See `flask mail list`.")
    row = mail.send_test(to, provider)
    if row is not None and row.status == "sent":
        click.echo(f"Sent to {to} via {row.provider_name}.")
    else:
        raise click.ClickException(f"Not sent: {row.last_error if row else 'unknown error'}")


@mail_group.command("retry", help="Send queued and failed emails again.")
def mail_retry():
    sent, failed = mail.retry_failed()
    click.echo(f"{sent} sent, {failed} still failing.")


@click.group("settings", help="Encrypted settings.")
def settings_group():
    pass


@settings_group.command(
    "rotate-key", help="Re-encrypt stored secrets after changing SETTINGS_ENCRYPTION_KEY."
)
@click.option(
    "--old-key", prompt=True, hide_input=True, help="The previous SETTINGS_ENCRYPTION_KEY."
)
def settings_rotate_key(old_key: str):
    count = 0
    for row in db.session.scalars(db.select(SmtpProvider)):
        if row.password_encrypted:
            row.password_encrypted = secrets.encrypt(
                secrets.decrypt(row.password_encrypted, old_key)
            )
            count += 1
    db.session.commit()
    click.echo(f"{count} secret(s) re-encrypted with the current key.")


@click.group("scca", help="SCCA reminders, escalation and renewal notices.")
def scca_group():
    pass


@scca_group.command(
    "run-reminders",
    help="Send the approval reminders, escalations and renewal notices that are due. Safe to "
    "run often (every 30 minutes): nothing is sent twice.",
)
@click.option("--now", "now_text", default=None, help="Pretend it is this UTC time (testing).")
@click.option("--ignore-window", is_flag=True, help="Send outside the weekday sending window.")
def scca_run_reminders(now_text: str | None, ignore_window: bool):
    from datetime import datetime

    from .services.scca import reminders

    now = datetime.fromisoformat(now_text) if now_text else None
    result = reminders.run(now, ignore_window=ignore_window)
    if result.skipped:
        click.echo(f"Nothing sent: {result.skipped}")
        return
    click.echo(
        f"{result.reminded} reminders, {result.escalated} escalations, "
        f"{result.renewal_notices} renewal notices, {result.overdue_notices} overdue notices."
    )


@click.group("ra", help="RA reminders, escalation and renewal notices.")
def ra_group():
    pass


@ra_group.command(
    "run-reminders",
    help="Send the RA sign-off reminders, escalations and renewal notices that are due. Safe "
    "to run often (every 30 minutes): nothing is sent twice.",
)
@click.option("--now", "now_text", default=None, help="Pretend it is this UTC time (testing).")
@click.option("--ignore-window", is_flag=True, help="Send outside the weekday sending window.")
def ra_run_reminders(now_text: str | None, ignore_window: bool):
    from datetime import datetime

    from .services.ra import reminders

    now = datetime.fromisoformat(now_text) if now_text else None
    result = reminders.run(now, ignore_window=ignore_window)
    if result.skipped:
        click.echo(f"Nothing sent: {result.skipped}")
        return
    click.echo(
        f"{result.reminded} reminders, {result.escalated} escalations, "
        f"{result.renewal_notices} renewal notices, {result.overdue_notices} overdue notices."
    )
