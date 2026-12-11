"""RA reminder emails, sent over SMTP from the sender in Administration > Email settings, like
SCCA's: a reminder to the signer whose step is waiting, an escalation to BCM, renewal notices
before an approved RA must be renewed and an overdue notice after.

A failed email never blocks anything: it stays in the email outbox with its error.
"""

from __future__ import annotations

import logging
from html import escape

from flask import current_app

from ...models import RaAssessment, User
from ..admin import mail
from .texts import role_title

logger = logging.getLogger(__name__)

MODULES = {"head_office": ("RA", "ra"), "branch": ("RA Branch", "ra-branch")}


def _module(assessment: RaAssessment) -> tuple[str, str]:
    return MODULES[assessment.formula_version.kind]


def _link(assessment: RaAssessment, section: str) -> str:
    base = current_app.config["PUBLIC_BASE_URL"]
    path = _module(assessment)[1]
    tab = "?tab=signoff" if section == "approval" else ""
    return f"{base}/{path}/{section}/{assessment.id}{tab}"


def _title(assessment: RaAssessment) -> str:
    ref = assessment.ref_no or f"{_module(assessment)[0]} #{assessment.id}"
    return f"{ref} – {assessment.location.name} {assessment.period_year}"


def _details(assessment: RaAssessment) -> str:
    level = assessment.highest_residual_level or "—"
    return (
        f"<p><b>Building:</b> {escape(assessment.location.name)}<br>"
        f"<b>Ref. no.:</b> {escape(assessment.ref_no or '—')}<br>"
        f"<b>Period:</b> {assessment.period_year}<br>"
        f"<b>Highest residual risk:</b> {escape(level)}</p>"
    )


def _step(assessment: RaAssessment) -> str:
    return escape(
        role_title(assessment.formula_version, assessment.current_signoff_role) or "the next step"
    )


def _who(user: User | None, fallback: str) -> str:
    return escape((user.display_name or user.email) if user else fallback)


def _send(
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
            mail.send(
                to, subject, html_body, reply_to=actor.email if actor else None, related=related
            )
        )
    except Exception as error:  # noqa: BLE001 (never block the run)
        logger.warning("Could not send the RA email to %s: %s", to, error)
        return False


def reminder(
    assessment: RaAssessment, signer: User | None, working_days: int, actor: User | None = None
) -> bool:
    """To the signer of the waiting step; from BCM (`actor`) when sent from the BCM board."""
    if actor is not None:
        lines = f"<p>{_who(actor, 'BCM')} asks you to review this risk assessment.</p>"
        subject = f"Reminder from BCM: {_title(assessment)}"
    else:
        lines = (
            f"<p>This risk assessment has waited <b>{working_days} working days</b> for your"
            " sign-off.</p>"
        )
        subject = f"Reminder: {_title(assessment)} waits for you"
    body = mail.layout(
        _title(assessment),
        f"{lines}<p>Your step: <b>{_step(assessment)}</b>. Please approve or reject it.</p>"
        f"{_details(assessment)}",
        _link(assessment, "approval"),
        "Open the sign-off",
    )
    return _send([signer], subject, body, actor=actor, related=assessment)


def revision_requested(
    assessment: RaAssessment,
    assessor: User | None,
    actor: User | None,
    comment: str | None,
    reopened: bool = False,
) -> bool:
    """To the assessor when an approver or BCM rejects their RA back to draft (Need revision),
    or BCM reopens their final RA."""
    done = "reopened" if reopened else "rejected"
    body = mail.layout(
        _title(assessment),
        f"<p>{_who(actor, 'BCM' if reopened else 'An approver')} {done} this risk assessment"
        " back to draft.</p>"
        f"<p><b>Comment:</b> {escape(comment or '—')}</p>"
        "<p>Open it, make the changes and submit it again.</p>"
        f"{_details(assessment)}",
        _link(assessment, "manage"),
        "Open the assessment",
    )
    return _send(
        [assessor],
        f"{done.capitalize()}: {_title(assessment)}",
        body,
        actor=actor,
        related=assessment,
    )


def revision_reminder(assessment: RaAssessment, assessor: User | None, working_days: int) -> bool:
    """Each working day while the rejected RA has no change saved (Need revision)."""
    body = mail.layout(
        _title(assessment),
        f"<p>This risk assessment was rejected {working_days} working day"
        f"{'' if working_days == 1 else 's'} ago and has no change saved since.</p>"
        f"<p><b>Comment:</b> {escape(assessment.returned_comment or '—')}</p>"
        "<p>Open it, make the changes and submit it again.</p>"
        f"{_details(assessment)}",
        _link(assessment, "manage"),
        "Open the assessment",
    )
    return _send(
        [assessor],
        f"Reminder: revise {_title(assessment)}",
        body,
        related=assessment,
    )


def escalation(
    assessment: RaAssessment,
    signer: User | None,
    working_days: int,
    bcm: list[User],
    extra: list[str],
) -> bool:
    body = mail.layout(
        f"Escalation: {_title(assessment)}",
        f"<p>The step <b>{_step(assessment)}</b> with {_who(signer, 'its signer')} has waited"
        f" <b>{working_days} working days</b>.</p>"
        "<p>BCM can send a reminder, change the signer, or approve it on the signer's behalf,"
        " from Approval &gt; BCM board.</p>" + _details(assessment),
        _link(assessment, "approval"),
        "Open the sign-off",
    )
    return _send(
        [signer, *bcm],
        f"Escalation: {_title(assessment)} has waited {working_days} working days",
        body,
        extra,
        related=assessment,
    )


def signer_changed(
    assessment: RaAssessment,
    signer: User,
    previous: User | None,
    actor: User | None,
    reason: str,
) -> bool:
    """To the new signer of the waiting step (copy to the one it was taken from)."""
    body = mail.layout(
        _title(assessment),
        f"<p>{_who(actor, 'BCM')} made you the signer of <b>{_step(assessment)}</b>, in place of"
        f" {_who(previous, 'nobody')}.</p><p><b>Reason:</b> {escape(reason)}</p>"
        "<p>Please approve or reject it.</p>" + _details(assessment),
        _link(assessment, "approval"),
        "Open the sign-off",
    )
    return _send(
        [signer, previous],
        f"You sign {_title(assessment)} now",
        body,
        actor=actor,
        related=assessment,
    )


def approved_on_behalf(
    assessment: RaAssessment,
    role: str,
    signer: User | None,
    actor: User | None,
    reason: str,
) -> bool:
    """To the signer whose step BCM approved for them, and the RA's team."""
    step = escape(role_title(assessment.formula_version, role) or role)
    body = mail.layout(
        _title(assessment),
        f"<p>{_who(actor, 'BCM')} approved <b>{step}</b> on behalf of"
        f" {_who(signer, 'its signer')}.</p><p><b>Reason:</b> {escape(reason)}</p>"
        "<p>The evidence is kept with the RA, on its Sign-off tab.</p>" + _details(assessment),
        _link(assessment, "approval"),
        "Open the sign-off",
    )
    return _send(
        [signer, assessment.created_by, assessment.lic_user],
        f"Approved on your behalf: {_title(assessment)}",
        body,
        actor=actor,
        related=assessment,
    )


def _team(assessment: RaAssessment) -> list[User | None]:
    return [assessment.lic_user, assessment.licom_user, assessment.created_by]


def renewal_notice(assessment: RaAssessment, renewal: str, days_left: int) -> bool:
    body = mail.layout(
        f"Renewal due: {_title(assessment)}",
        f"<p>The risk assessment of this building must be renewed by <b>{renewal}</b>, in"
        f" {days_left} days.</p><p>Start the new assessment from Manage &gt; New assessment;"
        " it can copy this one to review and update.</p>" + _details(assessment),
        _link(assessment, "monitoring"),
        "Open the assessment",
    )
    return _send(
        _team(assessment),
        f"{_module(assessment)[0]} renewal due in {days_left} days: {assessment.location.name}",
        body,
        related=assessment,
    )


def overdue_notice(
    assessment: RaAssessment, renewal: str, days_overdue: int, bcm: list[User], extra: list[str]
) -> bool:
    body = mail.layout(
        f"Renewal overdue: {_title(assessment)}",
        f"<p>The risk assessment of this building was due for renewal on <b>{renewal}</b> and"
        f" is {days_overdue} days overdue. No renewal is approved yet.</p>" + _details(assessment),
        _link(assessment, "monitoring"),
        "Open the assessment",
    )
    return _send(
        [*_team(assessment), *bcm],
        f"{_module(assessment)[0]} renewal overdue: {assessment.location.name}",
        body,
        extra,
        related=assessment,
    )


def annual_review_generated(assessment: RaAssessment, actor: User | None) -> bool:
    """Monitoring > Renewals > Generate annual review: to the new draft's LIC (who generated
    it) and LICOM, as SCCA tells its assessor and contributor."""
    body = mail.layout(
        f"Annual review started: {_title(assessment)}",
        f"<p>{_who(actor, 'BCM')} started the annual review of this building from its last final"
        " RA. The details, team, ratings and signers were copied: check each one and change"
        " anything that is different now, then submit it for approval.</p>" + _details(assessment),
        _link(assessment, "manage"),
        "Open the draft",
    )
    return _send(
        [assessment.lic_user, assessment.licom_user],
        f"Annual review started: {_title(assessment)}",
        body,
        actor=actor,
        related=assessment,
    )


# --- assessment windows (Annual review) -------------------------------------------------------


def _day(value) -> str:
    return f"{value.day} {value:%b %Y}" if value else "—"


def _renewals_link(kind: str) -> str:
    return f"{current_app.config['PUBLIC_BASE_URL']}/{MODULES[kind][1]}/monitoring?tab=renewals"


def _place_list(places: list) -> str:
    """(code, name, due date) of the buildings (branches), the first 30."""
    rows = "".join(
        f"<li>{escape(code or '—')} · {escape(name or '—')} — due {_day(due)}</li>"
        for code, name, due in places[:30]
    )
    more = f"<p>And {len(places) - 30} more.</p>" if len(places) > 30 else ""
    return f"<ul>{rows}</ul>{more}" if rows else ""


def window_open_notice(user: User, kind: str, window, label: str, places: list) -> bool:
    """An Annual review window opened: the buildings (branches) of the user's access scope due
    by the cut-off."""
    module = MODULES[kind][0]
    noun = "branches" if kind == "branch" else "buildings"
    body = mail.layout(
        f"{module} {label} window open: {window.name}",
        f"<p>The <b>{escape(label)}</b> window <b>{escape(window.name)}</b> of {module} is open"
        f" from {_day(window.starts_on)} to <b>{_day(window.ends_on)}</b>. Start the risk"
        f" assessment of each of the {noun} below before the window closes; after that it can"
        " only be started in the next window.</p>"
        f"<p>Renewals due by {_day(window.due_by or window.ends_on)}:</p>"
        f"{_place_list(places)}",
        _renewals_link(kind),
        "Open Renewals",
    )
    subject = f"{module} {label} window open until {_day(window.ends_on)}: {len(places)} due"
    return _send([user], subject, body)


def window_reminder_notice(
    user: User, kind: str, window, label: str, days_left: int, places: list, drafts: list
) -> bool:
    """`days_left` before an Annual review window closes: what isn't started yet and the user's
    drafts started in the window (ref no., building, edit-until date)."""
    module = MODULES[kind][0]
    parts = [
        f"<p>The <b>{escape(label)}</b> window <b>{escape(window.name)}</b> of {module} closes"
        f" on <b>{_day(window.ends_on)}</b>, in {days_left} days.</p>"
    ]
    if places:
        parts.append(f"<p>Not started yet:</p>{_place_list(places)}")
    if drafts:
        rows = "".join(
            f"<li>{escape(ref or '—')} · {escape(name or '—')} — submit by {_day(until)}</li>"
            for ref, name, until in drafts[:30]
        )
        parts.append(f"<p>Drafts to finish and submit:</p><ul>{rows}</ul>")
    body = mail.layout(
        f"{module} {label} window closes in {days_left} days",
        "".join(parts),
        _renewals_link(kind),
        "Open Renewals",
    )
    subject = f"{module} {label} window closes in {days_left} days: {window.name}"
    return _send([user], subject, body)
