"""BIANCA Approval: the sign-off steps of a submitted BIA, decided one after another.

Submit (submit.py) makes the sign-off boxes of the BIA's configuration and waits on the first
approver (`pending_role`). The signer of that step then:

- approves it: the next step with a signer becomes the pending one; after the last, the BIA is
  final (`finalised_at`), the BIA every Monitoring and renewal view counts;
- or returns it for changes, with a reason: the BIA goes back to its BCM Coordinator as a
  draft (`in_revision`), who fixes it and submits it again (the sign-off starts over).

Every decision is a row of `bianca_approval_events` (the history), and the next person to act
gets an email: the next signer, or the BCM Coordinator when the BIA is final or returned.

The Approval menu's lists are here too: my inbox (waiting on me), coming up (I sign a later
step) and my history (what I submitted, approved or returned).
"""

from __future__ import annotations

import logging
from html import escape

from flask import current_app
from werkzeug.exceptions import Conflict, Forbidden

from ...errors import ValidationFailed
from ...extensions import db
from ...models import BiancaApprovalEvent, BiancaAssessment, BiancaSignoff, User
from ..admin import mail
from ..scca.workdays import now_utc, working_days_between
from . import calculator as calc
from . import config

logger = logging.getLogger(__name__)

HISTORY_ACTIONS = ("submitted", "approved", "rejected")


# --- where a BIA stands ---------------------------------------------------------------------


def current_step(bia: BiancaAssessment) -> BiancaSignoff | None:
    """The sign-off box the BIA waits on (None unless in approval)."""
    if bia.status != "in_approval" or not bia.pending_role:
        return None
    return next((s for s in bia.signoffs if s.role == bia.pending_role), None)


def can_decide(bia: BiancaAssessment, user: User | None) -> bool:
    step = current_step(bia)
    return (
        user is not None
        and step is not None
        and step.status == "pending"
        and step.user_id == user.id
    )


def _step_title(bia: BiancaAssessment, role: str | None, cfg=None) -> str | None:
    if not role:
        return None
    cfg = cfg or config.load(bia)
    return cfg.ROLE_TITLES.get(role, role)


def signoff_rows(bia: BiancaAssessment) -> list[dict]:
    """The sign-off boxes in the order of the BIA's configuration, for the detail page."""
    cfg = config.load(bia)
    order = {role: i for i, role in enumerate(cfg.SIGNOFF_ROLES)}
    rows = sorted(bia.signoffs, key=lambda s: order.get(s.role, len(order)))
    return [
        {
            "role": s.role,
            "title": cfg.ROLE_TITLES.get(s.role, s.role),
            "name": s.name,
            "designation": s.designation,
            "user_id": s.user_id,
            "status": s.status,
            "current": bia.status == "in_approval" and s.role == bia.pending_role,
            "decided_at": s.decided_at.isoformat() + "Z" if s.decided_at else None,
            "decision_note": s.decision_note,
            "pending_since": s.pending_since.isoformat() + "Z" if s.pending_since else None,
        }
        for s in rows
    ]


# --- deciding -------------------------------------------------------------------------------


def _check(bia: BiancaAssessment, user: User) -> BiancaSignoff:
    if bia.status != "in_approval":
        raise Conflict("This BIA isn't waiting for approval.")
    step = current_step(bia)
    if step is None or step.status != "pending":
        raise Conflict("This BIA has no sign-off step waiting.")
    if step.user_id != user.id:
        raise Forbidden("Only the signer of the current step decides it.")
    return step


def _next_step(bia: BiancaAssessment, after: str, cfg) -> BiancaSignoff | None:
    roles = list(cfg.SIGNOFF_ROLES)
    later = roles[roles.index(after) + 1 :] if after in roles else []
    by_role = {s.role: s for s in bia.signoffs}
    for role in later:
        step = by_role.get(role)
        if step is not None and step.user_id is not None and step.status == "pending":
            return step
    return None


def approve(bia: BiancaAssessment, user: User, note: str | None = None) -> BiancaAssessment:
    """Approve the current step; the BIA moves to the next signer, or becomes final."""
    step = _check(bia, user)
    cfg = config.load(bia)
    now = now_utc()
    step.status = "approved"
    step.decided_at = now
    step.decision_note = (note or "").strip() or None
    bia.events.append(
        BiancaApprovalEvent(
            action="approved", role=step.role, actor_id=user.id, note=step.decision_note
        )
    )
    following = _next_step(bia, step.role, cfg)
    if following is not None:
        following.pending_since = now
        bia.pending_role = following.role
    else:
        bia.status = "final"
        bia.pending_role = None
        bia.finalised_at = now
        bia.events.append(BiancaApprovalEvent(action="finalised", role=step.role, actor_id=user.id))
    bia.updated_by_id = user.id
    db.session.flush()
    if following is not None:
        notify_turn(bia, following, cfg)
    else:
        _notify_owner(
            bia,
            f"{bia.ref_no or 'Your BIA'} is approved",
            [f"Every sign-off step approved {escape(bia.ref_no or 'the BIA')}: it is final now."],
            cfg,
        )
    return bia


def reject(bia: BiancaAssessment, user: User, note: str | None) -> BiancaAssessment:
    """Return the BIA to its BCM Coordinator for changes (a reason is required)."""
    reason = (note or "").strip()
    if not reason:
        raise ValidationFailed({"note": "Say what has to change."})
    step = _check(bia, user)
    cfg = config.load(bia)
    now = now_utc()
    step.status = "rejected"
    step.decided_at = now
    step.decision_note = reason
    # The later steps never got their turn; the sign-off starts over on the next submit.
    for other in bia.signoffs:
        if other is not step and other.status == "pending":
            other.status = None
            other.pending_since = None
    bia.events.append(
        BiancaApprovalEvent(action="rejected", role=step.role, actor_id=user.id, note=reason)
    )
    bia.status = "draft"
    bia.pending_role = None
    bia.updated_by_id = user.id
    db.session.flush()
    _notify_owner(
        bia,
        f"{bia.ref_no or 'Your BIA'} was returned for changes",
        [
            f"{escape(user.display_name or user.username)} "
            f"({escape(_step_title(bia, step.role, cfg) or step.role)}) returned the BIA:",
            f"<i>{escape(reason)}</i>",
            "Fix it in BIANCA > Manage and submit it again.",
        ],
        cfg,
        link=f"/bianca/manage/{bia.id}",
    )
    return bia


# --- emails ---------------------------------------------------------------------------------


def _url(path: str) -> str:
    return current_app.config.get("PUBLIC_BASE_URL", "http://localhost:3000").rstrip("/") + path


def _send(
    to: str | list[str] | None,
    subject: str,
    lines: list[str],
    bia,
    cfg,
    link: str,
    label: str,
):
    raw = [to] if isinstance(to, str) else list(to or [])
    recipients = sorted({e.strip().lower() for e in raw if e and "@" in e})
    if not recipients:
        return False
    cat = calc.highest_category([fn.category for fn in bia.functions], cfg) or "Not rated"
    body = "".join(f"<p>{line}</p>" for line in lines) + (
        f"<p><b>Group:</b> {escape(bia.org_group or '—')}<br>"
        f"<b>Directorate:</b> {escape(bia.directorate or '—')}<br>"
        f"<b>Ref. no.:</b> {escape(bia.ref_no or '—')}<br>"
        f"<b>Highest criticality:</b> {escape(cat)}</p>"
    )
    try:
        return bool(mail.send(recipients, subject, mail.layout(subject, body, _url(link), label)))
    except Exception as error:  # noqa: BLE001 - an email never blocks a decision
        logger.warning("Could not send the BIANCA approval email to %s: %s", recipients, error)
        return False


def notify_turn(bia: BiancaAssessment, step: BiancaSignoff, cfg=None) -> bool:
    """Tell the signer of `step` that the BIA waits on them."""
    cfg = cfg or config.load(bia)
    signer = db.session.get(User, step.user_id) if step.user_id else None
    if signer is None:
        return False
    title = _step_title(bia, step.role, cfg) or step.role
    return _send(
        signer.email,
        f"BIA {bia.ref_no or ''} waits for your sign-off".replace("  ", " "),
        [f"The BIA of {escape(bia.org_group or 'a Group')} waits for your sign-off as "
         f"<b>{escape(title)}</b>. Review it, then approve it or return it for changes."],
        bia,
        cfg,
        f"/bianca/approval/{bia.id}",
        "Open the BIA",
    )  # fmt: skip


def _notify_owner(bia, subject, lines, cfg, link: str | None = None) -> bool:
    from . import organization

    recipients: list[str] = []
    owner = bia.created_by
    if owner and owner.email:
        recipients.append(owner.email)
    if (assigned := organization.assigned_owner_email(bia)):
        recipients.append(assigned)
    return _send(
        recipients,
        subject,
        lines,
        bia,
        cfg,
        link or f"/bianca/manage/{bia.id}",
        "Open the BIA",
    )


# --- the Approval menu's lists --------------------------------------------------------------


def _waiting_row(bia: BiancaAssessment, step: BiancaSignoff | None, cfg=None) -> dict:
    cfg = cfg or config.load(bia)
    now = now_utc()
    current = current_step(bia)
    return {
        "id": bia.id,
        "ref_no": bia.ref_no,
        "directorate": bia.directorate,
        "sub_directorate": bia.sub_directorate,
        "org_group": bia.org_group,
        "functions": len(bia.functions),
        "highest_category": calc.highest_category([fn.category for fn in bia.functions], cfg),
        "step": bia.pending_role,
        "step_title": _step_title(bia, bia.pending_role, cfg),
        "signer": current.name if current else None,
        "my_step": step.role if step else None,
        "my_step_title": _step_title(bia, step.role, cfg) if step else None,
        "submitted_by": bia.created_by.display_name if bia.created_by else None,
        "submitted_at": bia.submitted_at.isoformat() + "Z" if bia.submitted_at else None,
        "pending_since": (
            current.pending_since.isoformat() + "Z" if current and current.pending_since else None
        ),
        "working_days_waiting": (
            working_days_between(current.pending_since, now)
            if current and current.pending_since
            else None
        ),
    }


def inbox(user: User) -> list[dict]:
    """In approval and waiting on `user` now, the longest waiting first."""
    rows = db.session.execute(
        db.select(BiancaAssessment, BiancaSignoff)
        .join(BiancaSignoff, BiancaSignoff.assessment_id == BiancaAssessment.id)
        .where(
            BiancaAssessment.status == "in_approval",
            BiancaSignoff.role == BiancaAssessment.pending_role,
            BiancaSignoff.user_id == user.id,
            BiancaSignoff.status == "pending",
        )
        .order_by(BiancaSignoff.pending_since.asc(), BiancaAssessment.id.asc())
    ).all()
    return [_waiting_row(bia, step) for bia, step in rows]


def upcoming(user: User) -> list[dict]:
    """In approval, where `user` signs a later step."""
    rows = db.session.execute(
        db.select(BiancaAssessment, BiancaSignoff)
        .join(BiancaSignoff, BiancaSignoff.assessment_id == BiancaAssessment.id)
        .where(
            BiancaAssessment.status == "in_approval",
            BiancaSignoff.role != BiancaAssessment.pending_role,
            BiancaSignoff.user_id == user.id,
            BiancaSignoff.status == "pending",
        )
        .order_by(BiancaAssessment.submitted_at.asc(), BiancaAssessment.id.asc())
    ).all()
    return [_waiting_row(bia, step) for bia, step in rows]


def history(user: User, action: str | None = None, q: str | None = None) -> list[dict]:
    """What `user` submitted, approved or returned, the newest first."""
    query = (
        db.select(BiancaApprovalEvent, BiancaAssessment)
        .join(BiancaAssessment, BiancaAssessment.id == BiancaApprovalEvent.assessment_id)
        .where(
            BiancaApprovalEvent.actor_id == user.id,
            BiancaApprovalEvent.action.in_(HISTORY_ACTIONS),
        )
    )
    if action in HISTORY_ACTIONS:
        query = query.where(BiancaApprovalEvent.action == action)
    if q:
        term = f"%{q}%"
        query = query.where(
            BiancaAssessment.ref_no.ilike(term)
            | BiancaAssessment.org_group.ilike(term)
            | BiancaAssessment.sub_directorate.ilike(term)
            | BiancaAssessment.directorate.ilike(term)
        )
    rows = db.session.execute(
        query.order_by(BiancaApprovalEvent.created_at.desc(), BiancaApprovalEvent.id.desc())
    ).all()
    out = []
    for event, bia in rows:
        out.append(
            {
                "id": event.id,
                "action": event.action,
                "role": event.role,
                "role_title": _step_title(bia, event.role),
                "note": event.note,
                "at": event.created_at.isoformat() + "Z" if event.created_at else None,
                "assessment": {
                    "id": bia.id,
                    "ref_no": bia.ref_no,
                    "org_group": bia.org_group,
                    "directorate": bia.directorate,
                    "status": bia.status,
                    "pending_role": bia.pending_role,
                    "in_revision": bia.in_revision,
                },
            }
        )
    return out
