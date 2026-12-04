"""Approval emails, sent over SMTP from the sender in Administration > Email settings.

Replies go to the person who acted (submitter, approver or rejecter). A failed email never
blocks the approval step: it stays in the email outbox with its error and is reported back
to the caller.
"""

from __future__ import annotations

import logging
from html import escape

from flask import current_app

from ...models import SccaAssessment, User
from ..admin import mail
from .roles import role_title

logger = logging.getLogger(__name__)


def send_mail(
    to: list[str],
    subject: str,
    html_body: str,
    reply_to: str | None = None,
    related: object | None = None,
) -> bool:
    return mail.send(to, subject, html_body, reply_to=reply_to, related=related)


def _deliver(
    recipients: list[User | None],
    subject: str,
    html_body: str,
    actor: User | None = None,
    related: object | None = None,
) -> bool:
    to = sorted({user.email for user in recipients if user is not None and user.email})
    if not to:
        return False
    try:
        return bool(
            send_mail(
                to, subject, html_body, reply_to=actor.email if actor else None, related=related
            )
        )
    except Exception as error:  # noqa: BLE001 (never block the approval step)
        logger.warning("Could not send the SCCA approval email to %s: %s", to, error)
        return False


def _link(assessment: SccaAssessment) -> str:
    base = current_app.config["PUBLIC_BASE_URL"]
    return f"{base}/scca/{assessment.id}?tab=result"


def _title(assessment: SccaAssessment) -> str:
    # Reference numbers already start with "SCCA-"; only a draft without one needs the word.
    ref = assessment.ref_no or f"SCCA #{assessment.id}"
    return f"{ref} – {assessment.application_name}"


def _body(assessment: SccaAssessment, lines: list[str]) -> str:
    paragraphs = "".join(f"<p>{line}</p>" for line in lines)
    category = escape(assessment.final_category or assessment.computed_category or "—")
    details = (
        f"{paragraphs}"
        f"<p><b>Application:</b> {escape(assessment.application_name)}<br>"
        f"<b>Ref. no.:</b> {escape(assessment.ref_no or '—')}<br>"
        f"<b>System criticality category:</b> {category}</p>"
    )
    return mail.layout(_title(assessment), details, _link(assessment), "Open the assessment")


def your_turn(assessment: SccaAssessment, approver: User | None, actor: User | None) -> bool:
    step = escape(role_title(assessment.pending_role))
    by = escape(actor.display_name or actor.email or "A colleague") if actor else "A colleague"
    return _deliver(
        [approver],
        f"Approval needed: {_title(assessment)}",
        _body(
            assessment,
            [
                f"{by} has sent this SCCA for your approval.",
                f"Your step: <b>{step}</b>. Please review it and approve or reject it.",
            ],
        ),
        actor,
        assessment,
    )


def rejected(assessment: SccaAssessment, actor: User | None, role: str, note: str) -> bool:
    by = escape(actor.display_name or "An approver") if actor else "An approver"
    return _deliver(
        [assessment.created_by, assessment.contributor],
        f"Rejected: {_title(assessment)}",
        _body(
            assessment,
            [
                f"{by} ({escape(role_title(role))}) rejected this SCCA. It is back in draft.",
                f"<b>Reason:</b> {escape(note)}",
            ],
        ),
        actor,
        assessment,
    )


def finalised(assessment: SccaAssessment) -> bool:
    return _deliver(
        [assessment.created_by, assessment.contributor],
        f"Approved: {_title(assessment)}",
        _body(assessment, ["All sign-off steps have approved this SCCA. It is now final."]),
        None,
        assessment,
    )


def _addresses(
    recipients: list[User | None],
    subject: str,
    html_body: str,
    extra: list[str] | None = None,
    actor: User | None = None,
    related: object | None = None,
) -> bool:
    to = sorted(
        {user.email for user in recipients if user is not None and user.email}
        | {address.strip().lower() for address in (extra or []) if address and "@" in address}
    )
    if not to:
        return False
    try:
        return bool(
            send_mail(
                to, subject, html_body, reply_to=actor.email if actor else None, related=related
            )
        )
    except Exception as error:  # noqa: BLE001 (never block the action)
        logger.warning("Could not send the SCCA email to %s: %s", to, error)
        return False


def _who(user: User | None, fallback: str = "A colleague") -> str:
    return escape((user.display_name or user.email) if user else fallback)


def annual_review_generated(assessment: SccaAssessment, actor: User | None) -> bool:
    """Generate annual review: the new draft's assessor and contributor."""
    due = assessment.due_date.strftime("%d %b %Y") if assessment.due_date else "—"
    return _addresses(
        [assessment.created_by, assessment.contributor],
        f"Annual review {_title(assessment)} is ready in Manage",
        _body(
            assessment,
            [
                f"{_who(actor, 'BCM')} generated this annual review from its last final SCCA"
                f" ({escape(assessment.renewal_of.ref_no if assessment.renewal_of else '—')}).",
                "It is a draft in Manage: review every tab, update what changed, then submit."
                f" Renewal date after this review: <b>{due}</b>.",
            ],
        ),
        None,
        actor,
        assessment,
    )


def nudge(assessment: SccaAssessment, approver: User | None, actor: User | None) -> bool:
    step = escape(role_title(assessment.pending_role))
    return _deliver(
        [approver],
        f"Reminder from BCM: {_title(assessment)}",
        _body(
            assessment,
            [
                f"{_who(actor, 'BCM')} asks you to review this SCCA.",
                f"It is waiting for your step: <b>{step}</b>. Please approve or reject it.",
            ],
        ),
        actor,
        assessment,
    )


def reassigned(
    assessment: SccaAssessment,
    role: str,
    new: User | None,
    previous: User | None,
    actor: User | None,
    reason: str,
) -> bool:
    step = escape(role_title(role))
    sent = _deliver(
        [new],
        f"Approval needed: {_title(assessment)}",
        _body(
            assessment,
            [
                f"{_who(actor, 'BCM')} has handed you the step <b>{step}</b> of this SCCA"
                f" (it was with {_who(previous, 'someone else')}).",
                f"<b>Reason:</b> {escape(reason)}",
                "Please review it and approve or reject it.",
            ],
        ),
        actor,
        assessment,
    )
    _deliver(
        [previous, assessment.created_by, assessment.contributor],
        f"Step reassigned: {_title(assessment)}",
        _body(
            assessment,
            [
                f"{_who(actor, 'BCM')} moved the step <b>{step}</b> from"
                f" {_who(previous, 'its approver')} to {_who(new)}.",
                f"<b>Reason:</b> {escape(reason)}",
            ],
        ),
        actor,
        assessment,
    )
    return sent


def approved_on_behalf(
    assessment: SccaAssessment, role: str, approver: User | None, actor: User | None, reason: str
) -> bool:
    step = escape(role_title(role))
    return _deliver(
        [approver, assessment.created_by, assessment.contributor],
        f"Approved on your behalf: {_title(assessment)}",
        _body(
            assessment,
            [
                f"{_who(actor, 'BCM')} approved the step <b>{step}</b> on behalf of"
                f" {_who(approver, 'its approver')}, with evidence attached to the SCCA.",
                f"<b>Reason:</b> {escape(reason)}",
            ],
        ),
        actor,
        assessment,
    )


def reminder(assessment: SccaAssessment, approver: User | None, working_days: int) -> bool:
    step = escape(role_title(assessment.pending_role))
    return _deliver(
        [approver],
        f"Reminder: {_title(assessment)} waits for you",
        _body(
            assessment,
            [
                f"This SCCA has waited <b>{working_days} working days</b> for your step:"
                f" <b>{step}</b>.",
                "Please review it and approve or reject it.",
            ],
        ),
        None,
        assessment,
    )


def escalation(
    assessment: SccaAssessment,
    approver: User | None,
    working_days: int,
    bcm: list[User],
    extra: list[str],
) -> bool:
    step = escape(role_title(assessment.pending_role))
    return _addresses(
        [approver, *bcm],
        f"Escalation: {_title(assessment)} has waited {working_days} working days",
        _body(
            assessment,
            [
                f"The step <b>{step}</b> with {_who(approver, 'its approver')} has waited"
                f" <b>{working_days} working days</b>.",
                "BCM can nudge the approver, reassign the step, or approve it on the"
                " approver's behalf with evidence, from Approval &gt; BCM board.",
            ],
        ),
        extra,
        None,
        assessment,
    )


def renewal_notice(assessment: SccaAssessment, days_left: int, owner: User | None) -> bool:
    base = current_app.config["PUBLIC_BASE_URL"]
    due = assessment.due_date.strftime("%d %b %Y") if assessment.due_date else "—"
    body = mail.layout(
        f"Renewal due: {_title(assessment)}",
        f"<p>This SCCA must be renewed by <b>{due}</b>, in {days_left} days"
        " (every 2 years).</p>"
        "<p>Start the renewal from the SCCA: it copies this assessment into a new draft to"
        " review, update and submit.</p>"
        f"<p><b>Application:</b> {escape(assessment.application_name)}<br>"
        f"<b>Ref. no.:</b> {escape(assessment.ref_no or '—')}</p>",
        f"{base}/scca/{assessment.id}",
        "Open the SCCA and start the renewal",
    )
    return _addresses(
        [assessment.created_by, assessment.contributor, owner],
        f"SCCA renewal due in {days_left} days: {assessment.application_name}",
        body,
        None,
        None,
        assessment,
    )


def overdue_notice(
    assessment: SccaAssessment,
    days_overdue: int,
    owner: User | None,
    bcm: list[User],
    extra: list[str],
) -> bool:
    base = current_app.config["PUBLIC_BASE_URL"]
    due = assessment.due_date.strftime("%d %b %Y") if assessment.due_date else "—"
    body = mail.layout(
        f"Renewal overdue: {_title(assessment)}",
        f"<p>This SCCA was due for renewal on <b>{due}</b> and is {days_overdue} days"
        " overdue. No renewal is final yet.</p>"
        f"<p><b>Application:</b> {escape(assessment.application_name)}<br>"
        f"<b>Ref. no.:</b> {escape(assessment.ref_no or '—')}</p>",
        f"{base}/scca/{assessment.id}",
        "Open the SCCA",
    )
    return _addresses(
        [assessment.created_by, assessment.contributor, owner, *bcm],
        f"SCCA renewal overdue: {assessment.application_name}",
        body,
        extra,
        None,
        assessment,
    )


# --- assessment windows (Annual review windows only) ------------------------------------------


def _day(value) -> str:
    return value.strftime("%d %b %Y") if value else "—"


def _app_list(apps: list, limit: int = 30) -> str:
    """apps: (code, name, due date) tuples."""
    rows = "".join(
        f"<li>{escape(code or '—')} · {escape(name or '—')} — due {_day(due)}</li>"
        for code, name, due in apps[:limit]
    )
    more = f"<p>… and {len(apps) - limit} more.</p>" if len(apps) > limit else ""
    return f"<ul>{rows}</ul>{more}" if rows else ""


def window_open_notice(user: User, window, label: str, apps: list) -> bool:
    """An Annual review window opened: the applications of the user's access scope due by
    the cut-off."""
    base = current_app.config["PUBLIC_BASE_URL"]
    body = mail.layout(
        f"{label} window open: {window.name}",
        f"<p>The <b>{escape(label)}</b> window <b>{escape(window.name)}</b> is open from"
        f" {_day(window.starts_on)} to <b>{_day(window.ends_on)}</b>. Start the SCCA of each"
        " application below before the window closes; after that it can only be started in"
        " the next window.</p>"
        f"<p>Applications due by {_day(window.due_by or window.ends_on)}:</p>"
        f"{_app_list(apps)}",
        f"{base}/scca/monitoring?tab=renewals",
        "Open Renewals",
    )
    return _addresses(
        [user], f"{label} window open until {_day(window.ends_on)}: {len(apps)} due", body
    )


def window_reminder_notice(
    user: User, window, label: str, days_left: int, apps: list, drafts: list
) -> bool:
    """`days_left` before an Annual review window closes: applications not started yet and
    the user's drafts started in the window (ref no., application, edit-until date)."""
    base = current_app.config["PUBLIC_BASE_URL"]
    parts = [
        f"<p>The <b>{escape(label)}</b> window <b>{escape(window.name)}</b> closes on"
        f" <b>{_day(window.ends_on)}</b>, in {days_left} days.</p>"
    ]
    if apps:
        parts.append(f"<p>Not started yet:</p>{_app_list(apps)}")
    if drafts:
        rows = "".join(
            f"<li>{escape(ref or '—')} · {escape(name or '—')} — submit by {_day(until)}</li>"
            for ref, name, until in drafts[:30]
        )
        parts.append(f"<p>Drafts to finish and submit:</p><ul>{rows}</ul>")
    body = mail.layout(
        f"{label} window closes in {days_left} days",
        "".join(parts),
        f"{base}/scca/monitoring?tab=renewals",
        "Open Renewals",
    )
    return _addresses([user], f"{label} window closes in {days_left} days: {window.name}", body)
