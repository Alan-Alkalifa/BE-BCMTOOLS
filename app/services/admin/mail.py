"""Email over SMTP. Admins keep several SMTP providers in `smtp_providers` (Gmail, Resend or
any other server; passwords and API keys encrypted) and choose the active one. Every email is
an `email_outbox` row: sent at once through the active provider, retried by `flask mail
retry` up to MAX_ATTEMPTS times. A failed email is logged on its row and never raises to the
caller."""

from __future__ import annotations

import logging
import re
import smtplib
import ssl
from datetime import UTC, datetime
from email.message import EmailMessage
from email.utils import formataddr, make_msgid
from html import escape

from flask import current_app
from werkzeug.exceptions import Conflict

from ...errors import ValidationFailed
from ...extensions import db
from ...models import EmailOutbox, SmtpProvider, User
from ...models.admin.mail import SMTP_KINDS, SMTP_SECURITY
from . import mail_layout, secrets

logger = logging.getLogger(__name__)

MAX_ATTEMPTS = 3
TIMEOUT_SECONDS = 20
DUMMY_DOMAINS = (
    "example.com",
    "example.org",
    "example.net",
    "example.edu",
    "example.co.id",
)
DUMMY_TLDS = (".example", ".test", ".invalid", ".local", ".localhost")
PROVIDER_FIELDS = (
    "name",
    "kind",
    "host",
    "port",
    "security",
    "username",
    "from_address",
    "from_name",
)


class MailNotConfigured(Exception):
    pass


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() + "Z" if value else None


def is_dummy_address(address: str) -> bool:
    """True for reserved/demo domains (example.com, .test, etc.) rejected by real SMTP relays."""
    clean = (address or "").strip().lower()
    if "@" not in clean:
        return True
    domain = clean.rsplit("@", 1)[-1]
    return domain in DUMMY_DOMAINS or domain == "localhost" or domain.endswith(DUMMY_TLDS)


def split_recipients(addresses: list[str]) -> tuple[list[str], list[str]]:
    """Return `(real_addresses, dummy_addresses)`, sorted and deduplicated."""
    unique = sorted({address.strip() for address in addresses if address and "@" in address})
    real = [address for address in unique if not is_dummy_address(address)]
    dummy = [address for address in unique if is_dummy_address(address)]
    return real, dummy


# --- providers ---------------------------------------------------------------------------


def providers() -> list[SmtpProvider]:
    """The active provider first, then the others by name."""
    return list(
        db.session.scalars(
            db.select(SmtpProvider).order_by(SmtpProvider.is_active.desc(), SmtpProvider.name)
        )
    )


def active_provider() -> SmtpProvider | None:
    return db.session.scalars(
        db.select(SmtpProvider).where(SmtpProvider.is_active.is_(True)).order_by(SmtpProvider.id)
    ).first()


def provider_view(row: SmtpProvider) -> dict:
    return {
        "id": row.id,
        "name": row.name,
        "kind": row.kind,
        "host": row.host,
        "port": row.port,
        "security": row.security,
        "username": row.username or "",
        "from_address": row.from_address,
        "from_name": row.from_name or "",
        "is_active": row.is_active,
        "password_set": bool(row.password_encrypted),
        "created_at": _iso(row.created_at),
        "updated_at": _iso(row.updated_at),
        "updated_by": row.updated_by.name if row.updated_by else None,
    }


def save_provider(
    row: SmtpProvider | None, data: dict, actor: User | None, password: str | None = None
) -> SmtpProvider:
    """Create (`row` None) or update a provider. `password`: None keeps the stored one, ""
    clears it, anything else replaces it."""
    if data.get("security") not in SMTP_SECURITY:
        raise ValidationFailed({"security": "Choose STARTTLS, SSL or none."})
    if data.get("kind") not in SMTP_KINDS:
        raise ValidationFailed({"kind": "Choose Gmail, Resend or another SMTP server."})
    clash = db.session.scalars(
        db.select(SmtpProvider.id).where(
            SmtpProvider.name == data["name"], SmtpProvider.id != (row.id if row else 0)
        )
    ).first()
    if clash is not None:
        raise ValidationFailed({"name": "Another provider already has this name."})
    row = row or SmtpProvider(is_active=False)
    for field in PROVIDER_FIELDS:
        setattr(row, field, data[field])
    if password is not None:
        row.password_encrypted = secrets.encrypt(password) if password else None
    row.updated_by_id = actor.id if actor else None
    db.session.add(row)
    db.session.flush()
    return row


def activate(row: SmtpProvider, actor: User | None) -> SmtpProvider:
    """Make `row` the provider every email goes through; the others stop sending."""
    if not row.password_encrypted and row.username:
        raise Conflict(f"Add the password or API key for {row.name} before using it.")
    for other in db.session.scalars(
        db.select(SmtpProvider).where(SmtpProvider.is_active.is_(True), SmtpProvider.id != row.id)
    ):
        other.is_active = False
    db.session.flush()
    row.is_active = True
    row.updated_by_id = actor.id if actor else None
    db.session.flush()
    return row


def deactivate(row: SmtpProvider, actor: User | None) -> SmtpProvider:
    """Stop sending through `row`. With no active provider, emails are logged as failed."""
    row.is_active = False
    row.updated_by_id = actor.id if actor else None
    db.session.flush()
    return row


def delete_provider(row: SmtpProvider) -> None:
    if row.is_active:
        raise Conflict("This provider sends the emails. Use another provider first.")
    db.session.delete(row)
    db.session.flush()


def layout(
    title: str,
    body_html: str,
    action_url: str | None = None,
    action_label: str = "Open BCM Tools",
    *,
    actions: list[tuple[str, str, str]] | None = None,
) -> str:
    """The HTML frame every BCM Tools email uses (see mail_layout.py)."""
    return mail_layout.render(title, body_html, action_url, action_label, actions=actions)


def _message(settings: SmtpProvider, row: EmailOutbox) -> EmailMessage:
    message = EmailMessage()
    message["Subject"] = row.subject
    message["From"] = formataddr((settings.from_name or "BCM Tools", settings.from_address))
    message["To"] = ", ".join(row.to)
    if row.reply_to:
        message["Reply-To"] = row.reply_to
    message["Message-ID"] = make_msgid(domain=settings.from_address.split("@")[-1])
    message.set_content("This email needs an HTML-capable mail client.")
    message.add_alternative(row.html_body, subtype="html")
    if f"cid:{mail_layout.LOGO_CID}" in row.html_body:
        # The logo travels inside the message, so it shows without loading remote images.
        message.get_body(("html",)).add_related(
            mail_layout.LOGO_PATH.read_bytes(),
            "image",
            "png",
            cid=f"<{mail_layout.LOGO_CID}>",
            filename="cimb-niaga-logo.png",
            disposition="inline",
        )
    return message


def transport(settings: SmtpProvider, message: EmailMessage) -> None:
    """Hand one message to the SMTP server. Tests replace this function."""
    password = secrets.decrypt(settings.password_encrypted) if settings.password_encrypted else None
    context = ssl.create_default_context()
    if settings.security == "ssl":
        server = smtplib.SMTP_SSL(
            settings.host, settings.port, timeout=TIMEOUT_SECONDS, context=context
        )
    else:
        server = smtplib.SMTP(settings.host, settings.port, timeout=TIMEOUT_SECONDS)
    with server:
        if settings.security == "starttls":
            server.starttls(context=context)
        if settings.username and password:
            server.login(settings.username, password)
        server.send_message(message)


_SECRET_LINK = re.compile(r"([?&#]token=)[^&#\"'<\s]+")


def deliver(row: EmailOutbox, provider: SmtpProvider | None = None) -> bool:
    """Send one outbox row through `provider`, by default the active one."""
    real, dummy = split_recipients(row.to or [])
    if real and dummy:
        logger.info(
            "Skipped dummy recipient(s) %s for email %s; sending to %s", dummy, row.id, real
        )
        row.to = real
    elif not real and not current_app.config.get("TESTING"):
        logger.info(
            "Skipped email %s (%r): all recipients are dummy (%s)", row.id, row.subject, dummy
        )
        return False

    settings = provider or active_provider()
    row.attempts += 1
    row.provider_name = settings.name if settings else None
    try:
        if settings is None or not settings.host:
            raise MailNotConfigured(
                "Email is off: no SMTP provider is active. Choose one in Administration >"
                " Email settings."
            )
        transport(settings, _message(settings, row))
    except Exception as error:  # noqa: BLE001 (any SMTP or settings failure: keep it on the row)
        row.status = "failed"
        row.last_error = str(error)[:2000]
        logger.warning("Email %s to %s failed: %s", row.id, row.to, error)
        db.session.commit()
        return False
    row.status, row.sent_at, row.last_error = "sent", _now(), None
    # Set-password links are single-use secrets: once the email is out, the stored copy loses
    # the token, so the outbox (and database backups) can't be used to take over an account.
    row.html_body = _SECRET_LINK.sub(r"\1[redacted]", row.html_body)
    db.session.commit()
    return True


def send(
    to: list[str],
    subject: str,
    html_body: str,
    *,
    reply_to: str | None = None,
    related: object | None = None,
    provider: SmtpProvider | None = None,
) -> bool:
    """Queue and send one email now, through `provider` or the active one. True when the SMTP
    server accepted it."""
    real, dummy = split_recipients(to)
    if real:
        if dummy:
            logger.info("Skipped dummy recipient(s) %s; sending %r to %s", dummy, subject, real)
        recipients = real
    elif current_app.config.get("TESTING") and dummy:
        # Unit tests intentionally use @example.com / @example.co.id fixtures against mocks.
        recipients = dummy
    else:
        if dummy:
            logger.info("Skipped sending %r: all recipients are dummy (%s)", subject, dummy)
        return False
    row = EmailOutbox(
        to=recipients,
        reply_to=reply_to,
        subject=subject[:255],
        html_body=html_body,
        status="queued",
        attempts=0,
        related_type=type(related).__tablename__ if related is not None else None,
        related_id=getattr(related, "id", None),
    )
    db.session.add(row)
    db.session.commit()
    return deliver(row, provider)


def retry_failed() -> tuple[int, int]:
    rows = db.session.scalars(
        db.select(EmailOutbox).where(
            EmailOutbox.status.in_(("queued", "failed")), EmailOutbox.attempts < MAX_ATTEMPTS
        )
    ).all()
    sent = sum(deliver(row) for row in rows)
    return sent, len(rows) - sent


def send_test(to: str, provider: SmtpProvider | None = None) -> EmailOutbox:
    """Send a test email through `provider` (active or not), by default the active one."""
    settings = provider or active_provider()
    name = escape(settings.name) if settings else "BCM Tools"
    body = layout(
        "Test email",
        f"<p>The SMTP provider <strong>{name}</strong> works: this message reached you.</p>",
        current_app.config["PUBLIC_BASE_URL"],
    )
    send([to], "BCM Tools test email", body, provider=provider)
    return db.session.scalars(db.select(EmailOutbox).order_by(EmailOutbox.id.desc())).first()
