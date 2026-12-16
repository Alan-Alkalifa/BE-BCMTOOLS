"""`flask` commands for operators: RBAC sync, admin accounts, SMTP settings, key rotation,
and the SCCA / BIANCA operational jobs."""

from __future__ import annotations

import click
from flask import Flask

from .extensions import db
from .models import SmtpProvider
from .services.admin import mail, rbac, secrets
from .services.auth import users

# APP_ENV of a production server: `prod` (config.DEPLOYED_ENVS); `production` is refused too.
PRODUCTION_ENVS = {"prod", "production"}
# Where `seed-demo --wipe-all` may delete every SCCA.
WIPE_ALL_ENVS = {"local", "dev"}


def _refuse_in_production(message: str) -> None:
    from flask import current_app

    if current_app.config.get("APP_ENV") in PRODUCTION_ENVS:
        raise click.ClickException(message)


def register_commands(app: Flask) -> None:
    app.cli.add_command(rbac_group)
    app.cli.add_command(users_group)
    app.cli.add_command(mail_group)
    app.cli.add_command(settings_group)
    app.cli.add_command(scca_group)
    app.cli.add_command(ra_group)
    app.cli.add_command(bianca_group)
    app.cli.add_command(bcp_group)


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


@users_group.command(
    "fill-phones",
    help="Give every user without a phone a dummy mobile (0812-8000-<id>) and copy it onto the "
    "draft BIAs' BCM Coordinator and Alternates. Not in production.",
)
def users_fill_phones():
    from .services.admin import dummy_phones

    _refuse_in_production("Dummy phones are never added in production.")
    filled = dummy_phones.fill()
    click.echo(
        f"{filled.users} users got a dummy mobile phone; "
        f"{filled.assessments} draft BIAs got the phone copied."
    )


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

    from .services.scca import job_runs, reminders

    now = datetime.fromisoformat(now_text) if now_text else None
    # Recorded for the BCM Control Center's health panel (skipped runs count as runs).
    result = job_runs.run(
        job_runs.REMINDERS, lambda: reminders.run(now, ignore_window=ignore_window)
    )
    if result.skipped:
        click.echo(f"Nothing sent: {result.skipped}")
        return
    click.echo(
        f"{result.reminded} reminders, {result.escalated} escalations, "
        f"{result.renewal_notices} renewal notices, {result.overdue_notices} overdue notices, "
        f"{result.window_notices} window emails."
    )


@scca_group.command(
    "window-transition",
    help="Rollout of the assessment windows: drafts of a Windows-only reason that were started "
    "before the windows (no edit-until date) can be changed and submitted until --until. Run it "
    "once when the version that marks the reasons Windows only is published (or as a draft).",
)
@click.option("--until", "until_text", required=True, help="Last day to edit, like 2027-01-31.")
def scca_window_transition(until_text: str):
    from datetime import date

    from .services.scca import windows

    try:
        until = date.fromisoformat(until_text)
    except ValueError as error:
        raise click.ClickException("Use a date like 2027-01-31.") from error
    result = windows.transition(until)
    if not result["reasons"]:
        click.echo("No reason is Windows only yet: nothing changed.")
        return
    click.echo(
        f"{result['drafts']} drafts ({', '.join(result['reasons'])}) can be edited until "
        f"{until.isoformat()}."
    )


@scca_group.command(
    "seed-demo",
    help="Create demo applications and SCCAs for every case in Manage, Approval and "
    "Monitoring. SIGNER is the user who sees the Approval cases. Not in production.",
)
@click.option("--signer", required=True, help="Email of the user who signs the demo steps.")
@click.option("--reset", is_flag=True, help="Delete the demo data first, then create it again.")
@click.option(
    "--wipe-all",
    is_flag=True,
    help="Delete EVERY SCCA in the database (not only the demo ones) first. Asks to confirm.",
)
@click.option(
    "--fill-users",
    is_flag=True,
    help="Give every user dummy HR fields where theirs are empty and link their supervisor.",
)
@click.option(
    "--no-windows",
    is_flag=True,
    help="Leave the assessment windows off: the active configuration version stays as it is "
    "and the W-cases are not made. By default the demo turns Annual review and New application "
    "to Windows only and adds windows marked (demo); reset-demo removes them.",
)
@click.option(
    "--password",
    prompt="Password for the demo users (empty: they can't sign in)",
    hide_input=True,
    default="",
    show_default=False,
    help="Password for the demo.*@example.com users.",
)
def scca_seed_demo(
    signer: str, reset: bool, wipe_all: bool, fill_users: bool, no_windows: bool, password: str
):
    from flask import current_app

    from .services.scca import demo

    _refuse_in_production("Demo data is never created in production.")
    if wipe_all and current_app.config.get("APP_ENV", "local") not in WIPE_ALL_ENVS:
        raise click.ClickException("--wipe-all deletes every SCCA: only on local or dev.")
    if wipe_all:
        from .extensions import db
        from .models import SccaAssessment

        count = db.session.scalar(db.select(db.func.count(SccaAssessment.id)))
        click.confirm(
            f"Delete all {count} SCCAs (drafts, approvals and finals), with their comments,"
            " approvals and reports? This can't be undone.",
            abort=True,
        )
        removed = demo.reset(all_sccas=True)
        click.echo(
            f"Removed {removed['sccas']} SCCAs and {removed['applications']} demo applications."
        )
    elif reset:
        removed = demo.reset()
        click.echo(
            f"Removed {removed['sccas']} demo SCCAs and {removed['applications']} applications."
        )
    try:
        result = demo.seed(
            signer.strip().lower(),
            password or None,
            fill_users=fill_users,
            with_windows=not no_windows,
        )
    except demo.DemoError as error:
        raise click.ClickException(str(error)) from error
    click.echo(f"{result['applications']} demo applications and {len(result['sccas'])} SCCAs:")
    for case, ref_no in result["sccas"].items():
        click.echo(f"  {case}: {ref_no}")
    click.echo("Demo users: " + ", ".join(result["users"]))
    if result["windows"]:
        click.echo(
            "Assessment windows on: Annual review and New application are Windows only in the"
            " active version. Demo windows:"
        )
        for line in result["windows"]:
            click.echo(f"  {line}")
    if fill_users:
        click.echo(f"Dummy HR fields filled in for {result['users_filled']} users.")
    if result["signer_profile"] == "kept":
        click.echo(f"{signer}: HR fields kept as they were (directorate, level).")
    else:
        click.echo(
            f"{signer}: HR fields were empty, {result['signer_profile']} (Administration >"
            " Users to change)."
        )
    if result["fixed_steps"]:
        click.echo(
            "Kept the fixed signer of: "
            + ", ".join(result["fixed_steps"])
            + ". Cases waiting on those steps wait on that signer instead of the demo one."
        )


@scca_group.command(
    "reset-demo",
    help="Delete the demo SCCAs, DEMO- applications, demo windows and window exceptions.",
)
def scca_reset_demo():

    from .services.scca import demo

    _refuse_in_production("There is no demo data in production.")
    removed = demo.reset()
    click.echo(f"Removed {removed['sccas']} demo SCCAs and {removed['applications']} applications.")


@scca_group.command(
    "seed-dr",
    help="Write the DR decision configuration of the standard (H.03.P.02.01 08.2026, Lampiran "
    "8-10: settings, DR type catalogue, system characteristics) into SCCA formula versions. "
    "Fills what is missing and is safe to repeat; --reset replaces what is saved. "
    "Not in production: there, edit it in Administration > SCCA configuration > DR decision.",
)
@click.option(
    "--version",
    "codes",
    multiple=True,
    help="Formula version code (repeatable). Default: every version that is not retired.",
)
@click.option("--reset", is_flag=True, help="Replace the saved configuration with the standard.")
def scca_seed_dr(codes: tuple[str, ...], reset: bool):
    from sqlalchemy import select

    from .models import SccaFormulaVersion
    from .services.scca import config as scca_config
    from .services.scca import dr

    _refuse_in_production(
        "Not in production: edit the DR decision in Administration > SCCA configuration."
    )
    query = select(SccaFormulaVersion).order_by(SccaFormulaVersion.id)
    query = (
        query.where(SccaFormulaVersion.code.in_(codes))
        if codes
        else query.where(SccaFormulaVersion.status != "retired")
    )
    versions = list(db.session.scalars(query))
    missing = sorted(set(codes) - {v.code for v in versions})
    if missing:
        raise click.ClickException(f"No formula version {', '.join(missing)}.")
    if not versions:
        raise click.ClickException("There is no formula version to seed.")
    result = dr.seed(
        versions,
        lambda v: scca_config.for_version(v).codes("category", active_only=False),
        reset=reset,
    )
    db.session.commit()
    scca_config.forget()
    for code, what in result:
        click.echo(f"{code}: {what}")


@click.group("ra", help="RA reminders, escalation and renewal notices.")
def ra_group():
    pass


@ra_group.command(
    "run-reminders",
    help="Send the RA sign-off reminders, escalations, renewal notices and Annual review window "
    "emails, and the reminders "
    "for buildings and disasters waiting for approval, that are due, and read BNPB's past "
    "disasters (DIBI), WHO's outbreak news, OpenAQ's air quality and GDELT's news per city when "
    "due. Safe to run "
    "often (every 30 minutes): nothing is sent twice.",
)
@click.option("--now", "now_text", default=None, help="Pretend it is this UTC time (testing).")
@click.option("--ignore-window", is_flag=True, help="Send outside the weekday sending window.")
def ra_run_reminders(now_text: str | None, ignore_window: bool):
    from datetime import datetime

    from .services.ra import (
        air_quality,
        dibi,
        firms,
        gdacs,
        gdelt,
        job_runs,
        outbreaks,
        reminders,
        sites_events,
        sites_places,
    )

    now = datetime.fromisoformat(now_text) if now_text else None
    # The scheduled reads of BNPB's past disasters, WHO's outbreak news and OpenAQ's air quality
    # ride on this run (every 30 minutes); each reads only when due, and a failure never stops
    # the reminders.
    try:
        synced = dibi.sync_if_due(at=now)
    except Exception as error:  # noqa: BLE001
        click.echo(f"DIBI not read: {error}", err=True)
    else:
        if synced is not None:
            click.echo(f"Read {synced.rows} DIBI records ({len(synced.errors)} years not read).")
    try:
        kept = outbreaks.sync_if_due(at=now)
    except Exception as error:  # noqa: BLE001
        click.echo(f"WHO not read: {error}", err=True)
    else:
        if kept is not None:
            click.echo(f"Kept {kept} WHO outbreak news items.")
    try:
        air = air_quality.sync_if_due(at=now)
    except Exception as error:  # noqa: BLE001
        click.echo(f"OpenAQ not read: {error}", err=True)
    else:
        if air is not None:
            click.echo(f"Read {air.read} buildings from OpenAQ ({len(air.errors)} not read).")
    try:
        news = gdelt.sync_if_due(at=now)
    except Exception as error:  # noqa: BLE001
        click.echo(f"GDELT history not read: {error}", err=True)
    else:
        if news is not None:
            click.echo(
                f"Read {news.pairs} cities and hazards from GDELT ({len(news.errors)} not read)."
            )
    try:
        fires = firms.sync_if_due(at=now)
    except Exception as error:  # noqa: BLE001
        click.echo(f"FIRMS history not read: {error}", err=True)
    else:
        if fires is not None:
            click.echo(
                f"Read {fires.buildings} buildings from NASA FIRMS in {fires.requests} requests "
                f"({len(fires.errors)} not read)."
            )
    try:
        alerts = gdacs.backfill_if_due(at=now)
    except Exception as error:  # noqa: BLE001
        click.echo(f"GDACS history not read: {error}", err=True)
    else:
        if alerts is not None:
            click.echo(
                f"GDACS history: {alerts.read} alerts read ({alerts.new} new) in "
                f"{alerts.pages} requests."
            )
    try:
        events = sites_events.sync_if_due(at=now)
    except Exception as error:  # noqa: BLE001
        click.echo(f"Sites disasters and incidents not read: {error}", err=True)
    else:
        if events is not None:
            click.echo(sites_events.summary(events))
    try:
        corrected = sites_places.sync_if_due(at=now)
    except Exception as error:  # noqa: BLE001
        click.echo(f"Sites emergency places not read: {error}", err=True)
    else:
        if corrected is not None:
            click.echo(sites_places.summary(corrected))
    # Recorded for the BCM Control Centers' health panel (skipped runs count as runs).
    result = job_runs.run(
        job_runs.REMINDERS, lambda: reminders.run(now, ignore_window=ignore_window)
    )
    waiting = (
        f"{result.approvals_reminded} approval reminders, "
        f"{result.approvals_escalated} approval escalations"
    )
    if result.skipped:
        click.echo(f"{waiting}. Nothing else sent: {result.skipped}")
        return
    click.echo(
        f"{result.reminded} reminders, {result.escalated} escalations, {waiting}, "
        f"{result.renewal_notices} renewal notices, {result.overdue_notices} overdue notices, "
        f"{result.window_notices} window emails."
    )


@ra_group.command(
    "sync-emergency-places",
    help="Read the hospitals, police stations and fire stations of each city from Geoapify "
    "into the emergency places table (GEOAPIFY_API_KEY): never-read cities that have a "
    "building first, then the other never-read ones, then those older than the refresh days. "
    "--if-due is what the scheduler loop runs: the night read from 01:00 to 05:00 WIB, and at "
    "any hour a never-read city that just got a building; silent when nothing is due.",
)
@click.option("--all", "everything", is_flag=True, help="Mark every city due first.")
@click.option("--city", "key", default=None, help="Read this city only (its key: a regency code).")
@click.option("--limit", type=int, default=None, help="Read at most this many cities.")
@click.option("--if-due", is_flag=True, help="Only what is due now, silently when nothing is.")
def ra_sync_emergency_places(everything: bool, key: str | None, limit: int | None, if_due: bool):
    from .services.ra import emergency_places

    if if_due:
        try:
            result = emergency_places.run_if_due()
        except Exception as error:  # noqa: BLE001 (the scheduler loop goes on)
            click.echo(f"Emergency places not read: {error}", err=True)
            return
        if result is not None:
            click.echo(emergency_places.summary(result))
        return
    if not emergency_places.has_key():
        raise click.ClickException("Set GEOAPIFY_API_KEY first (geoapify.com).")
    result = emergency_places.run(everything=everything, key=key, limit=limit)
    click.echo(emergency_places.summary(result))
    if result.errors:
        raise SystemExit(1)


@ra_group.command(
    "repair-licom",
    help="Find RAs that aren't final whose LICOM step signer differs from the LICOM on Details "
    "(or whose LICOM is the assessor) and fix the safe ones: a draft, Need revision, In "
    "revision, or an RA in approval whose LICOM step isn't signed yet, has the step follow "
    "Details. A LICOM who is the assessor, or a step already signed, is only listed for BCM to "
    "fix by hand. Audited per RA. --dry-run only lists.",
)
@click.option("--dry-run", is_flag=True, help="List what would change; change nothing.")
def ra_repair_licom(dry_run: bool):
    from .services.ra import licom_repair

    findings = licom_repair.repair(dry_run=dry_run)
    for finding in findings:
        click.echo(licom_repair.line(finding))
    fixable = sum(1 for item in findings if item.action == licom_repair.FIXED)
    verb = "would be fixed" if dry_run else "fixed"
    click.echo(f"{len(findings)} found: {fixable} {verb}, {len(findings) - fixable} left for BCM.")


@ra_group.command(
    "sync-sites-events",
    help="Read the disasters and incidents declared in the Sites app now (SITES_URL and the "
    "shared key): what changed since the last good read, or everything with --full.",
)
@click.option("--full", is_flag=True, help="Read everything in the review years.")
def ra_sync_sites_events(full: bool):
    from .services.ra import sites_events

    result = sites_events.sync(full=full)
    click.echo(sites_events.summary(result))
    if result.errors:
        raise SystemExit(1)


@ra_group.command(
    "window-transition",
    help="Rollout of the assessment windows: drafts of a Windows-only reason (RA HO and RA "
    "Branch) that were started before the windows (no edit-until date) can be changed and "
    "submitted until --until. Run it once when the version that marks the reasons Windows only "
    "is published (or as a draft).",
)
@click.option("--until", "until_text", required=True, help="Last day to edit, like 2027-01-31.")
def ra_window_transition(until_text: str):
    from datetime import date

    from .services.ra import windows

    try:
        until = date.fromisoformat(until_text)
    except ValueError as error:
        raise click.ClickException("Use a date like 2027-01-31.") from error
    result = windows.transition(until)
    if not result["reasons"]:
        click.echo("No reason is Windows only yet: nothing changed.")
        return
    modules = {"head_office": "RA HO", "branch": "RA Branch"}
    reasons = "; ".join(
        f"{modules[kind]}: {', '.join(found)}" for kind, found in result["reasons"].items()
    )
    click.echo(f"{result['drafts']} drafts ({reasons}) can be edited until {until.isoformat()}.")


@ra_group.command(
    "seed-demo",
    help="Create ten demo buildings and branches (DEMO ...), one per RA use case: renewals, "
    "sign-off waiting and escalated, returned, drafts, approvals of buildings and disasters. "
    "Each has its Organization (two head office directorates, OTAAI and CEBB, and the "
    "branches' Network directorate); the demo users get HR profiles with directorate heads, "
    "and an example D-3 access rule is added. SIGNER is the user who sees the Approval cases "
    "(made OTAAI's D-2 when their HR fields are empty). Not in production.",
)
@click.option("--signer", required=True, help="Email of the user who signs the demo steps.")
@click.option("--reset", is_flag=True, help="Delete the demo data first, then create it again.")
@click.option(
    "--no-windows",
    is_flag=True,
    help="Leave the assessment windows of the active RA versions as they are (no W cases).",
)
@click.option(
    "--password",
    prompt="Password for the demo users (empty: they can't sign in)",
    hide_input=True,
    default="",
    show_default=False,
    help="Password for the demo.ra.*@example.com users.",
)
def ra_seed_demo(signer: str, reset: bool, no_windows: bool, password: str):

    from .services.ra import demo

    _refuse_in_production("Demo data is never created in production.")
    if reset:
        removed = demo.reset()
        click.echo(
            f"Removed {removed['locations']} demo places, {removed['assessments']} RAs, "
            f"{removed['incidents']} disasters and {removed['rules']} demo access rule(s)."
        )
    try:
        result = demo.seed(signer.strip().lower(), password or None, with_windows=not no_windows)
    except demo.DemoError as error:
        raise click.ClickException(str(error)) from error
    click.echo(f"{result['locations']} demo buildings and branches:")
    for case, text in result["cases"].items():
        click.echo(f"  {case}: {text}")
    click.echo("Demo users: " + ", ".join(result["users"]))


@ra_group.command(
    "reset-demo",
    help="Delete the DEMO buildings and branches, their RAs and disasters, and the demo "
    "access rule.",
)
def ra_reset_demo():

    from .services.ra import demo

    _refuse_in_production("There is no demo data in production.")
    removed = demo.reset()
    click.echo(
        f"Removed {removed['locations']} demo places, {removed['assessments']} RAs, "
        f"{removed['incidents']} disasters and {removed['rules']} demo access rule(s)."
    )


@ra_group.command(
    "seed-buildings",
    help="Create five dummy head office buildings (DUMMY ...) with every tab filled in: details, "
    "map pin, emergency contacts, occupants, recovery team and call tree. Approved, with no RA "
    "yet. Not in production.",
)
@click.option("--reset", is_flag=True, help="Delete the dummy buildings first, then create them.")
def ra_seed_buildings(reset: bool):
    from .services.ra import sample_buildings

    _refuse_in_production("Dummy buildings are never created in production.")
    if reset:
        click.echo(f"Removed {sample_buildings.reset()} dummy buildings.")
    try:
        made = sample_buildings.seed()
    except sample_buildings.SampleError as error:
        raise click.ClickException(str(error)) from error
    click.echo(f"{len(made)} dummy buildings:")
    for location in made:
        click.echo(f"  {location.code}  {location.name}")


@ra_group.command("reset-buildings", help="Delete the DUMMY buildings and their RAs and disasters.")
def ra_reset_buildings():
    from .services.ra import sample_buildings

    _refuse_in_production("There are no dummy buildings in production.")
    click.echo(f"Removed {sample_buildings.reset()} dummy buildings.")


@ra_group.command(
    "poll-bmkg",
    help="Read BMKG's earthquake feeds (data.bmkg.go.id/gempabumi), keep the earthquakes of "
    "magnitude 5.0 or more or felt by people, and email BCM about a new one near a building or "
    "branch. Every 10 minutes it also reads BMKG's weather early warnings, and every hour "
    "GDELT's disaster news, NASA FIRMS's fire hotspots and GDACS's alerts for the map. Run it "
    "every few "
    "minutes (BMKG allows 60 requests a minute; a run makes 3).",
)
@click.option(
    "--from",
    "folder",
    type=click.Path(exists=True, file_okay=False),
    default=None,
    help="Read autogempa.json, gempaterkini.json and gempadirasakan.json from this folder "
    "instead of BMKG (tests, offline).",
)
def ra_poll_bmkg(folder: str | None):
    from .services.ra import bmkg, firms, gdacs, gdelt, weather

    result = bmkg.poll(bmkg.folder_feeder(folder) if folder else None)
    click.echo(
        f"Read {result.read} records: {result.kept} earthquakes kept ({result.new} new), "
        f"{result.skipped} skipped, {result.alerts} emails to BCM."
    )
    for error in result.errors:
        click.echo(f"Not read: {error}", err=True)
    # BMKG's weather early warnings ride on this run, every 10 minutes; a failure never stops it.
    if folder:
        return
    try:
        warned = weather.poll_if_due()
    except Exception as error:  # noqa: BLE001
        click.echo(f"Weather warnings not read: {error}", err=True)
    else:
        if warned is not None:
            click.echo(
                f"Weather warnings: {warned.listed} in the feed, {warned.new} new, "
                f"{warned.merged} merged into one already kept."
            )
    # GDELT's disaster news for the map rides on it too, every hour.
    try:
        news = gdelt.poll_if_due()
    except Exception as error:  # noqa: BLE001
        click.echo(f"GDELT news not read: {error}", err=True)
    else:
        if news is not None:
            titles = news.titles
            click.echo(
                f"GDELT news: {news.read} places read, {news.kept} new "
                f"({len(news.errors)} themes not read). Titles: {titles.kept} kept, "
                f"{titles.dropped} left out, {titles.waiting} waiting."
            )
    # NASA FIRMS's fire hotspots and GDACS's alerts for the map, every hour each.
    try:
        fires = firms.poll_if_due()
    except Exception as error:  # noqa: BLE001
        click.echo(f"FIRMS hotspots not read: {error}", err=True)
    else:
        if fires is not None:
            click.echo(
                f"FIRMS hotspots: {fires.read} read, {fires.kept} new "
                f"({len(fires.errors)} sources not read)."
            )
    try:
        alerts = gdacs.poll_if_due()
    except Exception as error:  # noqa: BLE001
        click.echo(f"GDACS alerts not read: {error}", err=True)
    else:
        if alerts is not None:
            click.echo(f"GDACS alerts: {alerts.read} over Indonesia, {alerts.new} new.")


@ra_group.command(
    "sync-gdelt",
    help="Read GDELT's disaster news now: the map's places (GKG GeoJSON, the last 24 hours) and "
    "the history of the cities and hazards due (DOC 2.0, Indonesian sources, 5 seconds apart). "
    "The scheduled runs read them on their own.",
)
@click.option("--map-only", is_flag=True, help="Read the map's places only.")
@click.option("--history-only", is_flag=True, help="Read the cities' history only.")
@click.option("--limit", type=int, default=None, help="City and hazard pairs to read (default 10).")
def ra_sync_gdelt(map_only: bool, history_only: bool, limit: int | None):
    from .services.ra import gdelt

    if not history_only:
        news = gdelt.poll()
        click.echo(
            f"GDELT news: {news.read} places read, {news.kept} new. Titles: "
            f"{news.titles.kept} kept, {news.titles.dropped} left out, "
            f"{news.titles.waiting} waiting."
        )
        for error in news.errors:
            click.echo(f"Not read: {error}", err=True)
    if not map_only:
        history = gdelt.sync(limit=limit)
        click.echo(f"GDELT history: {history.pairs} cities and hazards read.")
        for error in history.errors:
            click.echo(f"Not read: {error}", err=True)


@ra_group.command(
    "sync-firms",
    help="Read NASA FIRMS's fire hotspots now: the map (Indonesia, the last 7 days the first "
    "time) and the history of the buildings due (5 days per request). Needs FIRMS_MAP_KEY.",
)
@click.option("--map-only", is_flag=True, help="Read the map's hotspots only.")
@click.option("--history-only", is_flag=True, help="Read the buildings' history only.")
@click.option("--limit", type=int, default=None, help="History requests (default 150).")
def ra_sync_firms(map_only: bool, history_only: bool, limit: int | None):
    from .services.ra import firms

    if not firms.configured():
        raise click.ClickException("Set FIRMS_MAP_KEY first (firms.modaps.eosdis.nasa.gov/api).")
    if not history_only:
        fires = firms.poll()
        click.echo(f"FIRMS hotspots: {fires.read} read, {fires.kept} new.")
        for error in fires.errors:
            click.echo(f"Not read: {error}", err=True)
    if not map_only:
        history = firms.sync(limit=limit)
        click.echo(f"FIRMS history: {history.buildings} buildings in {history.requests} requests.")
        for error in history.errors:
            click.echo(f"Not read: {error}", err=True)


@ra_group.command(
    "sync-mediacloud",
    help="Read Media Cloud's news archive now for the incident hazards due, across Indonesia: "
    "the stories whose headline names the hazard and a regency or city, since 2016. Needs "
    "MEDIACLOUD_API_KEY.",
)
@click.option("--limit", type=int, default=None, help="Requests to make (default 10).")
@click.option(
    "--if-due",
    is_flag=True,
    help="The scheduled read (every 10 minutes): only while Media Cloud is on, not asked to "
    "wait and hazards are due; silent otherwise.",
)
def ra_sync_mediacloud(limit: int | None, if_due: bool):
    from .services.ra import mediacloud

    if if_due:
        try:
            due = mediacloud.sync_if_due()
        except Exception as error:  # noqa: BLE001 (the scheduler loop goes on)
            click.echo(f"Media Cloud history not read: {error}", err=True)
            return
        if due is not None:
            click.echo(
                f"Read {due.hazards} incident hazards from Media Cloud in "
                f"{due.requests} requests ({len(due.errors)} not read)."
            )
        return
    if not mediacloud.has_key():
        raise click.ClickException("Set MEDIACLOUD_API_KEY first (search.mediacloud.org).")
    if not mediacloud.collections_of():
        raise click.ClickException(mediacloud.NO_COLLECTION)
    result = mediacloud.sync(limit=limit)
    click.echo(
        f"Media Cloud history: {result.hazards} incident hazards read "
        f"in {result.requests} requests."
    )
    for problem in result.errors:
        click.echo(f"Not read: {problem}", err=True)


@ra_group.command(
    "sync-gdacs",
    help="Read GDACS's disaster alerts now: the last week for the map, then the past year a "
    "month at a time until it is in.",
)
@click.option("--map-only", is_flag=True, help="Read the last week only.")
@click.option("--limit", type=int, default=None, help="History requests (default 40).")
def ra_sync_gdacs(map_only: bool, limit: int | None):
    from .services.ra import gdacs

    alerts = gdacs.poll()
    click.echo(f"GDACS alerts: {alerts.read} over Indonesia, {alerts.new} new.")
    for error in alerts.errors:
        click.echo(f"Not read: {error}", err=True)
    if not map_only:
        history = gdacs.backfill(limit=limit)
        click.echo(f"GDACS history: {history.read} alerts read in {history.pages} requests.")
        for error in history.errors:
            click.echo(f"Not read: {error}", err=True)


@ra_group.command(
    "poll-weather",
    help="Read BMKG's weather early warnings (bmkg.go.id/alerts/nowcast) now and keep the new "
    "ones. `flask ra poll-bmkg` also reads them every 10 minutes.",
)
@click.option(
    "--from",
    "folder",
    type=click.Path(exists=True, file_okay=False),
    default=None,
    help="Read rss.xml and the alerts it lists from this folder instead of BMKG (offline).",
)
def ra_poll_weather(folder: str | None):
    from .services.ra import weather

    result = weather.poll(weather.folder_feeder(folder) if folder else None)
    click.echo(
        f"Weather warnings: {result.listed} in the feed, {result.new} new, "
        f"{result.merged} merged into one already kept."
    )
    for error in result.errors:
        click.echo(f"Not read: {error}", err=True)


@ra_group.command(
    "sync-dibi",
    help="Read BNPB's past disasters from DIBI (dibi.bnpb.go.id) now: the current and the "
    "previous year, and the years of the window not read yet. `flask ra run-reminders` also "
    "reads them when due (Sites configuration > Past disasters).",
)
@click.option(
    "--from",
    "folder",
    type=click.Path(exists=True, file_okay=False),
    default=None,
    help="Read <year>.json from this folder instead of DIBI (tests, offline).",
)
@click.option("--year", "years", type=int, multiple=True, help="Read only this year (repeatable).")
@click.option(
    "--all-years",
    "all_years",
    is_flag=True,
    help="Read every year of the window again (each year replaces its rows). Run it once after "
    "the migration that keeps every DIBI column (30f7dfc5a8fc), so older rows get them too.",
)
@click.option(
    "--file",
    "file",
    type=click.Path(exists=True, dir_okay=False),
    default=None,
    help="Keep the records of a DIBI download (Excel or CSV) instead of reading DIBI.",
)
def ra_sync_dibi(folder: str | None, years: tuple[int, ...], all_years: bool, file: str | None):
    from pathlib import Path

    from .services.ra import dibi

    if file:
        path = Path(file)
        kept = dibi.import_records(dibi.read_file(path.name, path.read_bytes()))
        click.echo(
            f"Kept {kept['kept']} of {kept['read']} records from {path.name} "
            f"({kept['skipped']} skipped), years {', '.join(map(str, kept['years']))}."
        )
        return
    chosen = dibi.window_years() if all_years else list(years) or None
    result = dibi.sync(dibi.folder_feeder(folder) if folder else None, years=chosen)
    click.echo(f"Read {result.rows} DIBI records for {', '.join(map(str, result.years))}.")
    for error in result.errors:
        click.echo(f"Not read: {error}", err=True)


@ra_group.command(
    "sync-outbreaks",
    help="Read WHO's Disease Outbreak News about the country (who.int) now. `flask ra "
    "run-reminders` also reads it once a day (Sites configuration > Past disasters).",
)
def ra_sync_outbreaks():
    from .services.ra import outbreaks

    try:
        kept = outbreaks.sync()
    except Exception as error:  # noqa: BLE001
        raise click.ClickException(f"WHO not read: {error}") from None
    click.echo(f"Kept {kept} WHO outbreak news items.")


@ra_group.command(
    "sync-air-quality",
    help="Read OpenAQ's PM2.5 near the buildings now: those due (never read or read more than "
    "the interval ago), or the one given. Needs OPENAQ_API_KEY. `flask ra run-reminders` also "
    "reads up to 10 buildings a run (Sites configuration > Past disasters).",
)
@click.option("--location-id", type=int, default=None, help="Read only this building.")
@click.option("--limit", type=int, default=None, help="Read at most this many buildings.")
def ra_sync_air_quality(location_id: int | None, limit: int | None):
    from .extensions import db
    from .models import RaLocation
    from .services.ra import air_quality

    locations = None
    if location_id is not None:
        location = db.session.get(RaLocation, location_id)
        if location is None or location.latitude is None or location.longitude is None:
            raise click.ClickException("No building with coordinates has that id.")
        locations = [location]
    result = air_quality.sync(locations=locations, limit=limit or air_quality.PER_RUN)
    click.echo(f"Read {result.read} buildings from OpenAQ.")
    for error in result.errors:
        click.echo(f"Not read: {error}", err=True)
    settings_error = air_quality.status_view()["error"]
    if settings_error and not result.errors:
        raise click.ClickException(settings_error)


@ra_group.command(
    "import-regions",
    help="Fill the region directory from the DataRegion workbook (until LDAP is connected).",
)
@click.argument("path", required=False, type=click.Path(exists=True, dir_okay=False))
@click.option(
    "--sample", is_flag=True, help="Load the structure of the sheet, without names, instead."
)
def ra_import_regions(path: str | None, sample: bool):
    from .errors import ValidationFailed
    from .services.ra import regions

    if bool(path) == sample:
        raise click.UsageError("Give the DataRegion workbook, or --sample.")
    try:
        rows = regions.sample_rows() if sample else regions.rows_from_workbook(path)
    except ValidationFailed as error:
        raise click.ClickException(next(iter(error.details.values()))) from error
    regions.replace(rows)
    areas = sum(1 for row in rows if row["group_name"])
    names = len({row["sub_directorate"] for row in rows})
    click.echo(f"Region directory: {names} regions and {areas} areas.")


@ra_group.command(
    "sync-wilayah",
    help="Read Indonesia's provinces, cities and districts into the region list's cache ahead "
    "of time (a few minutes). Answers younger than 30 days are kept unless --force.",
)
@click.option("--force", is_flag=True, help="Read everything again.")
def ra_sync_wilayah(force: bool):
    from .services.ra import wilayah

    result = wilayah.sync(force=force)
    for error in result.errors:
        click.echo(f"Not read: {error}", err=True)
    click.echo(
        f"{result.provinces} provinces, {result.regencies} cities and regencies, "
        f"{result.districts} districts in the cache ({result.read} read now, "
        f"{len(result.errors)} not read)."
    )
    if result.errors:
        if result.gave_up:
            click.echo("Stopped: the region list doesn't answer. Run it again later.", err=True)
        raise SystemExit(1)


@click.group("bcp", help="BCP configuration.")
def bcp_group():
    pass


@bcp_group.command(
    "seed-config",
    help="Create the baseline BCP configuration (template ver.23) if missing; preserve edits.",
)
def bcp_seed_config():
    from .services.bcp import config

    row = config.seed()
    db.session.commit()
    rbac.sync()
    click.echo(f"Active BCP configuration: {row.code}. Existing configuration was preserved.")


@bcp_group.command(
    "seed-demo",
    help="Create demo BCPs, one Group per step of BCP > Manage (waiting to start, half filled,"
    " ready to submit, in approval, invalid, no longer required), coordinated by OWNER."
    " Not in production.",
)
@click.option("--owner", required=True, help="Email (or username) of the account you demo with.")
@click.option("--reset", is_flag=True, help="Delete the demo BCPs and their demo BIAs first.")
def bcp_seed_demo(owner, reset):
    from .models import User
    from .services.auth import users
    from .services.bcp import demo

    _refuse_in_production("The BCP demo data is not allowed in production.")
    user = users.get_by_username(owner) or db.session.scalar(
        db.select(User).where(db.func.lower(User.email) == owner.strip().lower())
    )
    if user is None:
        raise click.ClickException(f"No user {owner}. Sign in once with that account first.")
    if reset:
        click.echo(f"Removed {demo.reset()} demo BCPs and their demo BIAs.")
    try:
        lines = demo.seed(user)
    except ValueError as error:
        raise click.ClickException(str(error)) from error
    click.echo(f"Demo BCPs for {user.display_name or user.email}:")
    for line in lines:
        click.echo(f"- {line}")
    click.echo("Open BCP > Manage with that account.")


@bcp_group.command(
    "seed-walkthrough",
    help="Mock data for trying BIA to BCP by hand: office buildings and applications when there"
    " are none, a signer when OWNER is alone, a complete draft BIA of OWNER's Group ready to"
    " submit, and a final BIA with locations waiting for its BCP. Not in production.",
)
@click.option("--owner", required=True, help="Email (or username) of the account you test with.")
@click.option("--reset", is_flag=True, help="Delete the walkthrough BIAs and their BCPs first.")
@click.option(
    "--group",
    default=None,
    help="Put a Group on OWNER's profile first: 'auto' (OWNER's own when free, else the first free"
    " Group of the organization structure) or a Group name. Leave out to keep the profile.",
)
def bcp_seed_walkthrough(owner, reset, group):
    from .models import User
    from .services.auth import users
    from .services.bcp import walkthrough
    from .services.ra.sample_buildings import SampleError

    _refuse_in_production("The walkthrough data is not allowed in production.")
    user = users.get_by_username(owner) or db.session.scalar(
        db.select(User).where(db.func.lower(User.email) == owner.strip().lower())
    )
    if user is None:
        raise click.ClickException(f"No user {owner}. Sign in once with that account first.")
    if reset:
        click.echo(f"Removed {walkthrough.reset(user)} walkthrough BIAs and their BCPs.")
    try:
        lines = walkthrough.seed(user, group)
    except (walkthrough.WalkthroughError, SampleError) as error:
        db.session.rollback()
        raise click.ClickException(str(error)) from error
    click.echo(f"Walkthrough data for {user.display_name or user.email}:")
    for line in lines:
        click.echo(f"- {line}")


@bcp_group.command(
    "run-reminders",
    help="Send the BCP approval reminders, escalations and renewal notices that are due. "
    "Safe to run often (every 30 minutes): nothing is sent twice.",
)
@click.option("--now", "now_text", default=None, help="Pretend it is this UTC time (testing).")
@click.option("--ignore-window", is_flag=True, help="Send outside the weekday sending window.")
def bcp_run_reminders(now_text: str | None, ignore_window: bool):
    from datetime import datetime

    from .services.bcp import reminders

    now = datetime.fromisoformat(now_text) if now_text else None
    result = reminders.run(now, ignore_window=ignore_window)
    if result.skipped:
        click.echo(f"Nothing sent: {result.skipped}")
        return
    click.echo(
        f"{result.reminded} reminders, {result.escalated} escalations, "
        f"{result.renewal_notices} renewal notices, {result.overdue_notices} overdue notices."
    )


@bcp_group.command(
    "seed-monitoring-demo",
    help="Create dummy BCPs for BCP > Monitoring, coordinated by OWNER: several Groups per status"
    " (draft, need/in revision, in approval, escalated, full approved, expired, cancelled,"
    " invalid, due in 90/60/30 days, overdue) over five directorates. Not in production.",
)
@click.option("--owner", required=True, help="Email (or username) of the account you demo with.")
@click.option("--reset", is_flag=True, help="Delete this dummy data first.")
@click.option(
    "--remind-to",
    default=None,
    help="A real email address to test the reminders with: its Groups wait on it, and every "
    "reminder of this data goes there only. Then run `flask bcp run-reminders --ignore-window`.",
)
@click.option(
    "--with-escalation",
    is_flag=True,
    help="With --remind-to: an escalation too. Escalations and overdue notices also copy BCM.",
)
@click.option("--few", is_flag=True, help="Only one Group per status (18 Groups).")
def bcp_seed_monitoring_demo(owner, reset, remind_to, with_escalation, few):
    from .models import User
    from .services.auth import users
    from .services.bcp import demo_monitoring

    _refuse_in_production("The BCP dummy data is not allowed in production.")
    user = users.get_by_username(owner) or db.session.scalar(
        db.select(User).where(db.func.lower(User.email) == owner.strip().lower())
    )
    if user is None:
        raise click.ClickException(f"No user {owner}. Sign in once with that account first.")
    if reset:
        click.echo(f"Removed {demo_monitoring.reset()} dummy BCPs and their dummy BIAs.")
    if with_escalation and not remind_to:
        raise click.ClickException("--with-escalation goes with --remind-to.")
    try:
        target = demo_monitoring.reminder_target(remind_to) if remind_to else None
        lines = demo_monitoring.seed(user, target, with_escalation, many=not few)
    except ValueError as error:
        raise click.ClickException(str(error)) from error
    click.echo(f"Dummy BCPs for {user.display_name or user.email}:")
    for line in lines:
        click.echo(f"- {line}")
    click.echo("Open BCP > Monitoring with an account that has bcp.monitor.")
    if target is not None:
        click.echo(
            f"Now send them: flask bcp run-reminders --ignore-window (emails {target.email}; "
            "an SMTP provider must be active in Administration > Email settings)."
        )


@click.group(
    "bianca",
    help="BIANCA config, reminders, escalation, renewal notices, and local demo data.",
)
def bianca_group():
    pass


@bianca_group.command(
    "run-reminders",
    help="Send the BIANCA approval reminders, escalations and renewal notices that are due. "
    "Safe to run often (every 30 minutes): nothing is sent twice.",
)
@click.option("--now", "now_text", default=None, help="Pretend it is this UTC time (testing).")
@click.option("--ignore-window", is_flag=True, help="Send outside the weekday sending window.")
def bianca_run_reminders(now_text: str | None, ignore_window: bool):
    from datetime import datetime

    from .services.bianca import job_runs, reminders

    now = datetime.fromisoformat(now_text) if now_text else None
    # Recorded for the BCM Control Center's health panel (skipped runs count as runs).
    result = job_runs.run(
        job_runs.REMINDERS, lambda: reminders.run(now, ignore_window=ignore_window)
    )
    if result.skipped:
        click.echo(f"Nothing sent: {result.skipped}")
        return
    click.echo(
        f"{result.reminded} reminders, {result.escalated} escalations, "
        f"{result.renewal_notices} renewal notices, {result.overdue_notices} overdue notices, "
        f"{result.window_notices} window emails."
    )


@bianca_group.command(
    "window-transition",
    help="Rollout of BIANCA assessment windows: unsubmitted drafts of a Windows-only reason "
    "with no edit-until date can be changed and submitted until --until.",
)
@click.option("--until", "until_text", required=True, help="Last day to edit, like 2027-01-31.")
def bianca_window_transition(until_text: str):
    from datetime import date

    from .services.bianca import windows

    try:
        until = date.fromisoformat(until_text)
    except ValueError as error:
        raise click.ClickException("Use an ISO date like 2027-01-31.") from error
    result = windows.transition(until)
    click.echo(
        f"{result['drafts']} draft(s) updated for {', '.join(result['reasons']) or 'no reason'}."
    )


@bianca_group.command(
    "seed-config", help="Create the baseline BIA configuration if missing; preserve edits."
)
def bianca_seed_config():
    from .services.bianca import config

    row = config.seed()
    db.session.commit()
    rbac.sync()
    click.echo(f"Active BIA configuration: {row.code}. Existing configuration was preserved.")


@bianca_group.command(
    "seed-function-master-demo",
    help="Demo data for Master data > Business functions: for a few Groups, the BIAs of three"
    " periods (final two years ago and last year, a draft this year) whose functions change from"
    " one period to the next, a function looked up by another Group, one row renamed and one"
    " taken off the lookup. OWNER makes the Master data changes and the BIAs of Groups without"
    " a user (a BCM Admin). Not in production.",
)
@click.option("--owner", required=True, help="Email (or username) of a BCM Admin.")
@click.option("--groups", default=4, show_default=True, help="How many Groups get demo BIAs.")
@click.option("--reset", is_flag=True, help="Delete the demo BIAs first, then create them again.")
def bianca_seed_function_master_demo(owner: str, groups: int, reset: bool):
    from .errors import ValidationFailed
    from .services.bianca import function_master_demo

    _refuse_in_production("BIA demo data is not allowed in production.")
    if reset:
        click.echo(f"Removed {function_master_demo.reset()} demo BIA(s).")
    try:
        result = function_master_demo.seed(owner, groups)
    except (ValueError, ValidationFailed) as error:
        detail = error.details if isinstance(error, ValidationFailed) else str(error)
        raise click.ClickException(str(detail)) from error
    for row in result["bias"]:
        made = row["ref_no"] or "skipped (the Group has a BIA this year)"
        click.echo(f"  {row['group']} {row['period']}: {made}")
    click.echo(f"Looked up: {result['looked_up'] or '-'}")
    click.echo(f"Renamed: {result['renamed'] or '-'}")
    click.echo(f"Off the lookup: {result['off'] or '-'}")
    click.echo("Open Administration > Master data > Business functions.")


@bianca_group.command(
    "reset-function-master-demo",
    help="Delete the demo BIAs of `flask bianca seed-function-master-demo` and the master rows"
    " only they had.",
)
def bianca_reset_function_master_demo():
    from .services.bianca import function_master_demo

    _refuse_in_production("BIA demo data is not allowed in production.")
    click.echo(f"Removed {function_master_demo.reset()} demo BIA(s).")


@bianca_group.command(
    "sync-function-master",
    help="Record every BIA's business functions in Master data > Business functions (one version"
    " per BIA). Safe to run again; the master also fills itself the first time it is read.",
)
def bianca_sync_function_master():
    from .services.bianca import function_master

    result = function_master.sync_all()
    db.session.commit()
    click.echo(
        f"{result['assessments']} BIA(s) read: {result['masters']} business function(s) in the"
        f" master, {result['removed']} no longer in any BIA removed."
    )


@bianca_group.command(
    "seed-org-demo",
    help="Demo data for Administration > Organization structure, named after the BIA workbook: "
    "units with HR users, unit details and history before a reorganisation, and (with --file) "
    "HR's unit list after it, to upload with Import from HR. Not in production.",
)
@click.option("--reset", is_flag=True, help="Delete the organization demo data first.")
@click.option(
    "--by", "by_email", default=None, help="Account shown as having recorded the history."
)
@click.option("--file", "file_path", default=None, help="Write the reorganised HR unit list here.")
def bianca_seed_org_demo(reset: bool, by_email: str | None, file_path: str | None):
    from .services.auth import users
    from .services.bianca import org_demo

    if reset:
        click.echo(f"Removed {org_demo.reset()} demo people and their units' history.")
    actor = users.get_by_username(by_email.strip().lower()) if by_email else None
    if by_email and actor is None:
        raise click.ClickException(f"No account {by_email}.")
    result = org_demo.seed(actor)
    db.session.commit()
    click.echo(
        f"{result['people']} demo people, {result['details']} units with details, "
        f"{result['history']} changes in the history."
    )
    if file_path:
        with open(file_path, "wb") as out:
            out.write(org_demo.reorganised_file())
        click.echo(f"Reorganised HR unit list: {file_path}")


@bianca_group.command(
    "seed-demo",
    help="Seed demo BIAs. With --owner alone: one draft for that user. With --owner and "
    "--count: COUNT demo BIAs for OWNER's Group (complete, incomplete and submitted ones, for "
    "trying Manage). With --all-groups (or no --owner): one realistic BIA for every active "
    "Group without a BIA yet (for Monitoring). Not in production.",
)
@click.option(
    "--owner",
    default=None,
    help="Existing active account. When given without --all-groups, seeds one draft for that user.",
)
@click.option(
    "--all-groups",
    is_flag=True,
    help="Seed one realistic demo BIA for every active org_group lacking any BIA yet.",
)
@click.option(
    "--count",
    default=None,
    type=click.IntRange(1, 100),
    help="With --owner: make this many demo BIAs for OWNER's Group (Manage).",
)
@click.option(
    "--reset",
    is_flag=True,
    help="With --owner and --count: delete OWNER's earlier Manage demo BIAs first.",
)
def bianca_seed_demo(owner: str | None, all_groups: bool, count: int | None, reset: bool):
    from .errors import ValidationFailed
    from .services.bianca import demo

    _refuse_in_production("BIA demo data is not allowed in production.")
    if owner and (count or reset) and not all_groups:
        _seed_manage_demo(owner, count, reset)
        return
    if all_groups or not owner:
        try:
            result = demo.seed_all_groups(fallback_owner=owner)
        except (ValueError, ValidationFailed) as error:
            detail = error.details if isinstance(error, ValidationFailed) else str(error)
            raise click.ClickException(str(detail)) from error
        click.echo(
            f"BIANCA demo: {len(result['created'])} group(s) seeded, "
            f"{len(result['skipped'])} skipped (already had BIA), "
            f"out of {result['total_groups']} active group(s)."
        )
        return

    user = users.get_by_username(owner)
    if user is None or not user.is_active or not user.org_group:
        raise click.ClickException("Choose an active existing user whose profile has a Group.")
    if "bianca.create" not in rbac.permission_codes(user):
        raise click.ClickException("The owner needs bianca.create permission.")
    try:
        bia, created = demo.seed_single(owner)
    except ValidationFailed as error:
        raise click.ClickException(str(error.details)) from error
    if not created:
        click.echo(f"Demo already exists: {bia.ref_no} (/bianca/manage/{bia.id}).")
        return
    click.echo(
        f"Demo draft created: {bia.ref_no} (/bianca/manage/{bia.id}). No approval or email sent."
    )


def _seed_manage_demo(owner: str, count: int | None, reset: bool) -> None:
    """`seed-demo --owner X --count N [--reset]`: N demo BIAs of X's Group (demo_manage)."""
    from .errors import ValidationFailed
    from .services.bianca import demo_manage

    user = users.get_by_username(owner)
    if user is None:
        raise click.ClickException(f"No user {owner}.")
    if not user.org_group:
        raise click.ClickException(
            f"{owner} has no Group (directorate, sub directorate, group) in the profile."
        )
    try:
        if reset:
            click.echo(f"{demo_manage.reset(user)} earlier demo BIAs deleted.")
        made = demo_manage.seed(user, count or 10)
    except ValidationFailed as error:
        db.session.rollback()
        raise click.ClickException(" ".join(error.details.values())) from error
    db.session.commit()
    click.echo(f"{len(made)} demo BIAs created for {owner}:")
    for bia in made:
        click.echo(f"  {bia.ref_no}  {bia.status:<12} {len(bia.functions)} functions")


@bianca_group.command(
    "reset-demo", help="Delete the DEMO BIA assessments created by `flask bianca seed-demo`."
)
def bianca_reset_demo():
    from .services.bianca import demo, demo_manage

    _refuse_in_production("There is no demo data in production.")
    removed = demo.reset() + demo_manage.reset_all()
    db.session.commit()
    click.echo(f"Removed {removed} demo BIA assessment(s).")
