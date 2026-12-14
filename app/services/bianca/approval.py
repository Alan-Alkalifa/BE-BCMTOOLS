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
import secrets
from html import escape
from typing import Any

from flask import current_app
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer
from sqlalchemy import and_, or_
from werkzeug.exceptions import Conflict, Forbidden

from ...errors import ValidationFailed
from ...extensions import db
from ...models import BiancaApprovalEvent, BiancaAssessment, BiancaSignoff, User
from ..admin import audit, mail, rbac
from ..scca.workdays import local, now_utc, working_days_between
from . import activity, attachments, config, email_templates
from . import calculator as calc
from . import settings as bianca_settings

logger = logging.getLogger(__name__)

HISTORY_ACTIONS = ("submitted", "approved", "rejected", "approved_on_behalf", "reassigned")
EMAIL_ACTION_TTL_SECONDS = 7 * 24 * 60 * 60
EMAIL_ACTION_SALT = "bianca-email-action"


class EmailActionError(Exception):
    """Typed failure for email approval token verification and execution."""

    def __init__(self, status_code: int, code: str, message: str):
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message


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
        and not _is_participant(bia, user)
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
    steps_by_role = {step["code"]: step for step in cfg.SIGNOFF_STEPS}
    rows = sorted(bia.signoffs, key=lambda s: order.get(s.role, len(order)))
    return [
        {
            "role": s.role,
            "title": cfg.ROLE_TITLES.get(s.role, s.role),
            "bcm_role": steps_by_role.get(s.role, {}).get("bcm_role"),
            "name": s.name,
            "designation": s.designation,
            "user_id": s.user_id,
            "status": s.status,
            "current": bia.status == "in_approval" and s.role == bia.pending_role,
            "decided_at": s.decided_at.isoformat() + "Z" if s.decided_at else None,
            "decision_note": s.decision_note,
            "pending_since": s.pending_since.isoformat() + "Z" if s.pending_since else None,
            "on_behalf_by": s.on_behalf_by.display_name if s.on_behalf_by else None,
        }
        for s in rows
    ]


# --- deciding -------------------------------------------------------------------------------


STALE = "Someone else acted on this step at the same time. Reload the BIA and try again."


def _lock_bia(bia_id: int) -> None:
    """Lock the parent BIA row inside the current transaction so transitions serialize."""
    if db.engine.dialect.name not in ("mysql", "mariadb"):
        return
    db.session.execute(
        db.select(BiancaAssessment.id).where(BiancaAssessment.id == bia_id).with_for_update()
    )


def _claim_step(
    step: BiancaSignoff,
    signer_id: int | None,
    *,
    expected_status: str | None = "pending",
    **values,
) -> None:
    """Take a sign-off step atomically so concurrent decisions or reassignments cannot both win."""
    filters = [
        BiancaSignoff.id == step.id,
        (
            BiancaSignoff.status == expected_status
            if expected_status is not None
            else BiancaSignoff.status.is_(None)
        ),
        (
            BiancaSignoff.user_id == signer_id
            if signer_id is not None
            else BiancaSignoff.user_id.is_(None)
        ),
    ]
    claimed = db.session.execute(
        db.update(BiancaSignoff)
        .where(*filters)
        .values(**values)
        .execution_options(synchronize_session=False)
    )
    if claimed.rowcount != 1:  # type: ignore[attr-defined]
        db.session.rollback()
        raise Conflict(STALE)


def _check(bia: BiancaAssessment, user: User) -> BiancaSignoff:
    if bia.status != "in_approval":
        raise Conflict("This BIA isn't waiting for approval.")
    step = current_step(bia)
    if step is None or step.status != "pending":
        raise Conflict("This BIA has no sign-off step waiting.")
    if step.user_id != user.id:
        raise Forbidden("Only the signer of the current step decides it.")
    if _is_participant(bia, user):
        raise Forbidden(
            "You created or coordinate this BIA, so you cannot approve or reject it."
            " Ask BCM to reassign the step."
        )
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


def _complete_source_update(bia: BiancaAssessment, actor: User, role: str) -> None:
    """Clear Need Update on the source Final BIA once its update draft becomes Final."""
    if bia.renewal_of_id is None:
        return
    from . import shared

    shared.repoint_on_final(bia.renewal_of_id, bia, actor)
    src = db.session.get(BiancaAssessment, bia.renewal_of_id)
    if src is None or not src.needs_update:
        return
    src.needs_update = False
    note = f"Updated by {bia.ref_no or f'BIA #{bia.id}'}"
    src.events.append(
        BiancaApprovalEvent(action="update_completed", role=role, actor_id=actor.id, note=note)
    )
    audit.record(
        "bianca.need_update_completed",
        actor,
        target=src,
        detail={"updated_by_id": bia.id, "updated_by_ref": bia.ref_no},
    )


def approve(
    bia: BiancaAssessment, user: User, note: str | None = None, *, via: str | None = None
) -> tuple[BiancaAssessment, bool]:
    """Approve the current step; the BIA moves to the next signer, or becomes final."""
    step = _check(bia, user)
    _lock_bia(bia.id)
    _claim_step(
        step, step.user_id, expected_status="pending", status="approved", action_token_jti=None
    )
    cfg = config.load(bia)
    now = now_utc()
    prev_status = bia.status
    step.status = "approved"
    step.decided_at = now
    step.decision_note = (note or "").strip() or None
    step.action_token_jti = None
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
    activity.record(
        "email_approved" if via == "email" else "approved",
        bia,
        user,
        role=step.role,
        note=activity.short(step.decision_note),
        via=via,
        status=prev_status,
    )
    if bia.status == "final":
        _complete_source_update(bia, user, step.role)
        if bia.needs_update:
            from . import org_changes

            if not org_changes.stale((bia.directorate, bia.sub_directorate, bia.org_group)):
                bia.needs_update = False
                bia.events.append(
                    BiancaApprovalEvent(
                        action="update_completed",
                        role=step.role,
                        actor_id=user.id,
                        note="Approved after Need Update alignment",
                    )
                )
                audit.record(
                    "bianca.need_update_completed",
                    user,
                    target=bia,
                    detail={"updated_by_id": bia.id, "updated_by_ref": bia.ref_no},
                )
        activity.record(
            "finalised",
            bia,
            user,
            role=step.role,
            status_from=prev_status,
            status_to="final",
        )
    db.session.flush()
    if following is not None:
        sent = notify_turn(bia, following, cfg)
    else:
        sent = _notify_owner(
            bia,
            f"{bia.ref_no or 'Your BIA'} is approved",
            [f"Every sign-off step approved {escape(bia.ref_no or 'the BIA')}: it is final now."],
            cfg,
            template_key="approved_final",
            context={
                "actor_name": user.display_name or user.username,
                "step_title": _step_title(bia, step.role, cfg) or step.role,
            },
        )
    return bia, sent


def reject(
    bia: BiancaAssessment, user: User, note: str | None, *, via: str | None = None
) -> tuple[BiancaAssessment, bool]:
    """Return the BIA to its BCM Coordinator for changes (a reason is required)."""
    reason = (note or "").strip()
    if not reason:
        raise ValidationFailed({"note": "Say what has to change."})
    step = _check(bia, user)
    _lock_bia(bia.id)
    _claim_step(
        step, step.user_id, expected_status="pending", status="rejected", action_token_jti=None
    )
    cfg = config.load(bia)
    now = now_utc()
    prev_status = bia.status
    step.status = "rejected"
    step.decided_at = now
    step.decision_note = reason
    step.action_token_jti = None
    # The later steps never got their turn; the sign-off starts over on the next submit.
    for other in bia.signoffs:
        if other is not step:
            other.action_token_jti = None
            if other.status == "pending":
                other.status = None
                other.pending_since = None
    bia.events.append(
        BiancaApprovalEvent(action="rejected", role=step.role, actor_id=user.id, note=reason)
    )
    bia.status = "draft"
    bia.pending_role = None
    bia.updated_by_id = user.id
    activity.record(
        "email_rejected" if via == "email" else "rejected",
        bia,
        user,
        role=step.role,
        note=activity.short(reason),
        via=via,
        status_from=prev_status,
        status_to="draft",
    )
    db.session.flush()
    sent = _notify_owner(
        bia,
        f"{bia.ref_no or 'Your BIA'} was returned for changes",
        [
            f"{escape(user.display_name or user.username)} "
            f"({escape(_step_title(bia, step.role, cfg) or step.role)}) returned the BIA:",
            f"<i>{escape(reason)}</i>",
            "Fix it in BIA > Manage and submit it again.",
        ],
        cfg,
        link=f"/bianca/manage/{bia.id}",
        template_key="returned",
        context={
            "actor_name": user.display_name or user.username,
            "step_title": _step_title(bia, step.role, cfg) or step.role,
            "reason": reason,
        },
    )
    return bia, sent


# --- emails ---------------------------------------------------------------------------------


def _url(path: str) -> str:
    return current_app.config.get("PUBLIC_BASE_URL", "http://localhost:3000").rstrip("/") + path


def _email_serializer() -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(current_app.config["SECRET_KEY"], salt=EMAIL_ACTION_SALT)


def _ensure_action_jti(step: BiancaSignoff, *, rotate: bool = False) -> str:
    if rotate or not step.action_token_jti:
        step.action_token_jti = secrets.token_urlsafe(24)
        db.session.flush()
    return step.action_token_jti


def email_action_buttons(
    bia: BiancaAssessment, step: BiancaSignoff, *, rotate: bool = False
) -> list[tuple[str, str, str]]:
    """Build single-use confirmation URLs (Approve & Return) plus Excel download for the signer."""
    if not step.user_id:
        return []
    jti = _ensure_action_jti(step, rotate=rotate)
    serializer = _email_serializer()
    base_payload = {"jti": jti, "bia_id": bia.id, "role": step.role, "user_id": step.user_id}
    approve_token = serializer.dumps({**base_payload, "intent": "approve"})
    reject_token = serializer.dumps({**base_payload, "intent": "reject"})
    export_token = serializer.dumps({**base_payload, "intent": "export"})
    return [
        (_url(f"/bianca/email-action?token={approve_token}"), "Approve BIA", "approve"),
        (_url(f"/bianca/email-action?token={reject_token}"), "Return for Revision", "reject"),
        (
            _url(f"/api/bianca/approvals/email-action/export?token={export_token}"),
            "Download Excel",
            "neutral",
        ),
    ]


def _send_result(
    to: str | list[str] | None,
    subject: str,
    lines: list[str],
    bia,
    cfg,
    link: str,
    label: str,
    *,
    actions: list[tuple[str, str, str]] | None = None,
) -> tuple[bool, str | None]:
    raw = [to] if isinstance(to, str) else list(to or [])
    recipients = sorted({e.strip().lower() for e in raw if e and "@" in e})
    if not recipients:
        return False, "No recipient email address."
    cat = calc.highest_category([fn.category for fn in bia.functions], cfg) or "Not rated"
    mtd = calc.shortest_mtd([fn.expected_mtd for fn in bia.functions], cfg) or "—"
    submitted_by = bia.created_by.display_name or bia.created_by.username if bia.created_by else "—"
    body = "".join(f"<p>{line}</p>" for line in lines) + (
        f"<p><b>Group:</b> {escape(bia.org_group or '—')}<br>"
        f"<b>Directorate:</b> {escape(bia.directorate or '—')}<br>"
        f"<b>Ref. no.:</b> {escape(bia.ref_no or '—')}<br>"
        f"<b>Highest criticality:</b> {escape(cat)}<br>"
        f"<b>Shortest MTD:</b> {escape(mtd)}<br>"
        f"<b>Business functions:</b> {len(bia.functions)}<br>"
        f"<b>Submitted by:</b> {escape(submitted_by)}</p>"
    )
    try:
        ok = bool(
            mail.send(
                recipients,
                subject,
                mail.layout(subject, body, _url(link), label, actions=actions),
            )
        )
        return ok, None if ok else activity.last_mail_error(recipients, bia)
    except Exception as error:  # noqa: BLE001 - an email never blocks a decision
        logger.warning("Could not send the BIANCA approval email to %s: %s", recipients, error)
        return False, activity.last_mail_error(recipients, bia, fallback=str(error))


def _send(
    to: str | list[str] | None,
    subject: str,
    lines: list[str],
    bia,
    cfg,
    link: str,
    label: str,
    *,
    actions: list[tuple[str, str, str]] | None = None,
) -> bool:
    sent, _ = _send_result(to, subject, lines, bia, cfg, link, label, actions=actions)
    return sent


def _send_template_result(
    key: str,
    to: str | list[str] | None,
    bia,
    cfg,
    link: str,
    label: str,
    *,
    context: dict[str, object] | None = None,
    actions: list[tuple[str, str, str]] | None = None,
) -> tuple[bool, str | None]:
    raw = [to] if isinstance(to, str) else list(to or [])
    recipients = sorted({e.strip().lower() for e in raw if e and "@" in e})
    if not recipients:
        return False, "No recipient email address."
    try:
        subject, html = email_templates.render_email(
            key,
            bia,
            cfg=cfg,
            context=context,
            link=_url(link),
            link_label=label,
            actions=actions,
        )
        ok = bool(mail.send(recipients, subject, html))
        return ok, None if ok else activity.last_mail_error(recipients, bia)
    except Exception as error:  # noqa: BLE001 - an email never blocks a decision
        logger.warning("Could not send the BIANCA approval email to %s: %s", recipients, error)
        return False, activity.last_mail_error(recipients, bia, fallback=str(error))


def _record_email_failure(
    bia: BiancaAssessment,
    actor: User | None,
    recipients: list[str],
    *,
    role: str | None = None,
    to_name: str | None = None,
    error: str | None = None,
) -> None:
    activity.record_failure(
        "email_failed",
        bia,
        actor,
        role=role,
        to_name=to_name,
        error=error or activity.last_mail_error(recipients, bia),
    )


def notify_turn(
    bia: BiancaAssessment, step: BiancaSignoff, cfg=None, *, rotate: bool = True
) -> bool:
    """Tell the signer of `step` that the BIA waits on them, with direct confirmation links."""
    cfg = cfg or config.load(bia)
    signer = db.session.get(User, step.user_id) if step.user_id else None
    if signer is None:
        return False
    title = _step_title(bia, step.role, cfg) or step.role
    actions = (
        None if _is_participant(bia, signer) else email_action_buttons(bia, step, rotate=rotate)
    )
    sent, err = _send_template_result(
        "approval_turn",
        signer.email,
        bia,
        cfg,
        f"/bianca/approval/{bia.id}",
        "Review Complete BIA in BCM Tools",
        context={
            "step_title": title,
            "approver_name": signer.display_name or signer.username,
        },
        actions=actions,
    )
    if not sent:
        _record_email_failure(
            bia,
            None,
            [signer.email] if signer.email else [],
            role=step.role,
            to_name=signer.display_name or signer.username,
            error=err,
        )
    return sent


def _notify_owner(
    bia,
    subject,
    lines,
    cfg,
    link: str | None = None,
    *,
    template_key: str | None = None,
    context: dict[str, object] | None = None,
) -> bool:
    from . import organization

    recipients: list[str] = []
    owner = bia.created_by
    if owner and owner.email:
        recipients.append(owner.email)
    if assigned := organization.assigned_owner_email(bia):
        recipients.append(assigned)
    if template_key:
        sent, err = _send_template_result(
            template_key,
            recipients,
            bia,
            cfg,
            link or f"/bianca/manage/{bia.id}",
            "Open the BIA",
            context=context,
        )
    else:
        sent, err = _send_result(
            recipients,
            subject,
            lines,
            bia,
            cfg,
            link or f"/bianca/manage/{bia.id}",
            "Open the BIA",
        )
    if not sent and recipients:
        _record_email_failure(bia, None, recipients, to_name=", ".join(recipients), error=err)
    return sent


# --- the Approval menu's lists --------------------------------------------------------------


def _waiting_row(bia: BiancaAssessment, step: BiancaSignoff | None, cfg=None) -> dict:
    cfg = cfg or config.load(bia)
    now = now_utc()
    current = current_step(bia)
    steps_before_mine: int | None = None
    if step is not None and bia.pending_role:
        order = {role: i for i, role in enumerate(cfg.SIGNOFF_ROLES)}
        cur_idx = order.get(bia.pending_role, -1)
        my_idx = order.get(step.role, -1)
        if 0 <= cur_idx < my_idx:
            pending_roles = {s.role for s in bia.signoffs if s.status == "pending"}
            steps_before_mine = sum(
                1 for role in cfg.SIGNOFF_ROLES[cur_idx:my_idx] if role in pending_roles
            )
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
        "steps_before_mine": steps_before_mine,
        "submitted_by": (
            (bia.created_by.display_name or bia.created_by.username) if bia.created_by else None
        ),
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
    items = [_waiting_row(bia, step) for bia, step in rows if not _is_participant(bia, user)]
    from . import shared

    items.extend(shared.inbox(user))
    items.sort(key=lambda row: (row.get("pending_since") or "", row["id"]))
    return items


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
    items = [_waiting_row(bia, step) for bia, step in rows if not _is_participant(bia, user)]
    from . import shared

    items.extend(shared.upcoming(user))
    return sorted(
        items,
        key=lambda row: row["steps_before_mine"] if row["steps_before_mine"] is not None else 999,
    )


def history(user: User, action: str | None = None, q: str | None = None) -> list[dict]:
    """What `user` submitted, approved, returned, reassigned or approved on behalf, newest first."""
    query = (
        db.select(BiancaApprovalEvent, BiancaAssessment)
        .join(BiancaAssessment, BiancaAssessment.id == BiancaApprovalEvent.assessment_id)
        .where(
            BiancaApprovalEvent.action.in_(HISTORY_ACTIONS),
            or_(
                BiancaApprovalEvent.actor_id == user.id,
                and_(
                    BiancaApprovalEvent.action.in_(("approved_on_behalf", "reassigned")),
                    or_(
                        BiancaApprovalEvent.from_user_id == user.id,
                        BiancaApprovalEvent.to_user_id == user.id,
                    ),
                ),
            ),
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
    from . import shared

    out.extend(shared.history(user, action=action, q=q))
    out.sort(key=lambda item: (item.get("at") or "", item["id"]), reverse=True)
    return out


# --- BCM board: board list, nudge, reassign, approve on behalf -------------------------------

WAIT_LEVELS = ("ok", "reminder", "escalated")


def is_admin(user: User | None) -> bool:
    """True when `user` holds the `administrator` system role."""
    return user is not None and any(r.code == rbac.ADMINISTRATOR for r in user.roles)


PARTICIPANT_SIGNER_ERROR = "The BIA creator or BCM coordinator cannot be assigned as a signer."


def participant_ids(bia: BiancaAssessment) -> set[int]:
    """User IDs of the BIA's creator and BCM coordinator (SoD scope).

    Alternates are intentionally excluded so they may still serve as sign-off approvers
    when designated on a step, while the creator and BCM coordinator remain blocked from
    self-approving, reassigning, or approving on behalf of their own BIA.
    """
    ids = {
        bia.created_by_id,
        bia.bcm_coordinator_id,
    }
    return {uid for uid in ids if uid is not None}


def is_participant_id(bia: BiancaAssessment, user_id: int | None) -> bool:
    """True when `user_id` created or coordinates this BIA."""
    return user_id is not None and user_id in participant_ids(bia)


def _is_participant(bia: BiancaAssessment, user: User | None) -> bool:
    """True when `user` created or coordinates this BIA (cannot act on its approval)."""
    return user is not None and is_participant_id(bia, user.id)


def board_step_options() -> list[dict[str, str]]:
    """Approval step options from active BIA config for the Board step filter dropdown."""
    cfg = config.load()
    return [
        {"code": step["code"], "title": step.get("title") or step["code"]}
        for step in cfg.SIGNOFF_STEPS
    ]


def _bcm_step(bia: BiancaAssessment, actor: User | None) -> BiancaSignoff:
    if bia.status != "in_approval":
        raise Conflict("This BIA isn't waiting for approval.")
    if _is_participant(bia, actor):
        raise Forbidden(
            "You created or coordinate this BIA, so you cannot intervene in its approval."
        )
    step = current_step(bia)
    if step is None or step.status != "pending":
        raise Conflict("This BIA has no sign-off step waiting.")
    return step


def board(
    actor: User,
    *,
    step: str | None = None,
    approver_id: int | None = None,
    level: str | None = None,
    category: str | None = None,
    q: str | None = None,
    include_steps: bool = False,
) -> list[dict]:
    """Every BIA in approval, for BCM, with what this BCM user may do on each."""
    now = now_utc()
    s_cfg = bianca_settings.get()
    reminder_days = int(s_cfg.get("reminder_after_days", 3))
    escalation_days = int(s_cfg.get("escalate_after_days", 7))
    rows = db.session.scalars(
        db.select(BiancaAssessment)
        .where(BiancaAssessment.status == "in_approval")
        .order_by(BiancaAssessment.submitted_at.asc(), BiancaAssessment.id.asc())
    ).all()
    term = (q or "").strip().lower()
    items: list[dict] = []
    for bia in rows:
        bia_cfg = config.load(bia)
        pending_role = bia.pending_role
        signoff = current_step(bia)
        wait_since_dt = (
            (signoff.pending_since if signoff and signoff.pending_since else None)
            or bia.submitted_at
            or bia.updated_at
            or now
        )
        wait_days = max(0, working_days_between(wait_since_dt, now))
        reminders = (signoff.reminders_sent or 0) if signoff else 0
        escalated_at = (
            signoff.escalated_at.date().isoformat() if signoff and signoff.escalated_at else None
        )
        if escalated_at or wait_days >= escalation_days:
            row_level = "escalated"
        elif wait_days >= reminder_days:
            row_level = "reminder"
        else:
            row_level = "ok"
        highest = calc.highest_category([fn.category for fn in bia.functions], bia_cfg)
        step_title = _step_title(bia, pending_role, bia_cfg) or pending_role
        approver_name = signoff.name if signoff else None
        approver_uid = signoff.user_id if signoff else None

        if step and pending_role != step:
            continue
        if approver_id and approver_uid != approver_id:
            continue
        if level and row_level != level:
            continue
        if category and highest != category:
            continue
        if term and not any(
            term in (val or "").lower()
            for val in (
                bia.ref_no,
                bia.org_group,
                bia.sub_directorate,
                bia.directorate,
                approver_name,
                step_title,
            )
        ):
            continue

        item = {
            "id": bia.id,
            "ref_no": bia.ref_no,
            "org_group": bia.org_group,
            "sub_directorate": bia.sub_directorate,
            "directorate": bia.directorate,
            "functions": len(bia.functions),
            "highest_category": highest,
            "step": pending_role,
            "step_title": step_title,
            "approver": approver_name,
            "approver_id": approver_uid,
            "waiting_since": wait_since_dt.date().isoformat(),
            "working_days_waiting": wait_days,
            "reminders_sent": reminders,
            "escalated_at": escalated_at,
            "level": row_level,
            "can_act": not _is_participant(bia, actor),
        }
        if include_steps:
            item["steps"] = signoff_rows(bia)
        items.append(item)
    from . import shared

    items.extend(
        shared.board(
            actor,
            step=step,
            approver_id=approver_id,
            level=level,
            category=category,
            q=q,
            include_steps=include_steps,
        )
    )
    items.sort(key=lambda x: (-x["working_days_waiting"], x["id"]))
    return items


def nudge(bia: BiancaAssessment, actor: User) -> tuple[BiancaAssessment, bool]:
    """Remind the current approver now. Counts as a reminder; once per step per day."""
    if bia.status != "in_approval":
        raise Conflict("This BIA isn't waiting for approval.")
    step = current_step(bia)
    if step is None or step.status != "pending":
        raise Conflict("This BIA has no sign-off step waiting.")
    if step.user_id is None:
        raise Conflict("This step has no assigned signer yet.")
    now = now_utc()
    if step.last_reminded_at and local(step.last_reminded_at).date() == local(now).date():
        raise Conflict("The approver was already reminded today. Try again tomorrow.")
    step.reminders_sent = (step.reminders_sent or 0) + 1
    step.last_reminded_at = now
    bia.events.append(
        BiancaApprovalEvent(
            action="nudged",
            role=step.role,
            actor_id=actor.id,
            to_user_id=step.user_id,
        )
    )
    db.session.flush()
    cfg = config.load(bia)
    signer = db.session.get(User, step.user_id) if step.user_id else None
    sent = False
    send_err: str | None = None
    if signer and signer.email:
        title = _step_title(bia, step.role, cfg) or step.role
        actions = (
            None if _is_participant(bia, signer) else email_action_buttons(bia, step, rotate=False)
        )
        since = step.pending_since or bia.submitted_at or bia.created_at or now
        days = max(0, working_days_between(since, now))
        sent, send_err = _send_template_result(
            "reminder_manual",
            signer.email,
            bia,
            cfg,
            f"/bianca/approval/{bia.id}",
            "Review Complete BIA in BCM Tools",
            context={
                "actor_name": actor.display_name or actor.username,
                "step_title": title,
                "days_waiting": days,
                "approver_name": signer.display_name or signer.username,
            },
            actions=actions,
        )
    else:
        send_err = "Signer has no email address."
    signer_name = signer.display_name if signer else None
    if sent:
        activity.record("nudged", bia, actor, role=step.role, to_name=signer_name)
    else:
        activity.record_failure(
            "nudged",
            bia,
            actor,
            role=step.role,
            to_name=signer_name,
            error=send_err
            or activity.last_mail_error([signer.email] if signer and signer.email else [], bia),
        )
    return bia, sent


def reassign(
    bia: BiancaAssessment,
    actor: User,
    user_id: int,
    reason: str | None,
    role: str | None = None,
) -> tuple[BiancaAssessment, bool]:
    """Assign/reassign a pending approval step (current or admin-picked) to another user."""
    admin = is_admin(actor)
    _lock_bia(bia.id)
    if db.engine.dialect.name in ("mysql", "mariadb"):
        db.session.expire(bia, ["status", "pending_role", "signoffs"])
    if bia.status != "in_approval":
        raise Conflict("This BIA isn't waiting for approval.")
    if _is_participant(bia, actor):
        raise Forbidden(
            "You created or coordinate this BIA, so you cannot intervene in its approval."
        )
    cfg = config.load(bia)
    if role and role != bia.pending_role:
        if not admin:
            raise Forbidden("Only an Administrator can assign another approval step.")
        step = next((s for s in bia.signoffs if s.role == role), None)
        if step is None:
            raise ValidationFailed({"role": "Choose a valid sign-off step."})
        if step.status == "approved":
            raise Conflict("This step has already been approved.")
        roles = list(cfg.SIGNOFF_ROLES)
        if (
            bia.pending_role in roles
            and role in roles
            and roles.index(role) < roles.index(bia.pending_role)
        ):
            raise Conflict("This step has already passed.")
    else:
        step = current_step(bia)
        if step is None or step.status != "pending":
            raise Conflict("This BIA has no sign-off step waiting.")

    clean_reason = (reason or "").strip()
    if not clean_reason:
        raise ValidationFailed({"reason": "Say why the step moves to someone else."})
    target = db.session.get(User, user_id)
    if target is None or not target.is_active:
        raise ValidationFailed({"user_id": "Choose an active user."})
    if target.id == step.user_id:
        raise ValidationFailed({"user_id": "This user already holds the step."})
    if "bianca.access" not in rbac.permission_codes(target):
        raise ValidationFailed({"user_id": "This user does not have BIA access."})
    step_cfg: dict[str, Any] = next((s for s in cfg.SIGNOFF_STEPS if s["code"] == step.role), {})
    if bcm_role := step_cfg.get("bcm_role"):
        if problem := config.signer_problem(target.id, bcm_role):
            raise ValidationFailed({"user_id": problem})
    if _is_participant(bia, target):
        raise ValidationFailed({"user_id": PARTICIPANT_SIGNER_ERROR})
    previous_id = step.user_id
    prev_status = step.status
    _claim_step(
        step,
        previous_id,
        expected_status=prev_status,
        user_id=target.id,
        status="pending",
        action_token_jti=None,
    )
    previous = db.session.get(User, previous_id) if previous_id else None
    now = now_utc()
    is_current = step.role == bia.pending_role
    step.user_id = target.id
    step.name = target.display_name or target.username
    step.designation = target.job_title
    step.status = "pending"
    step.action_token_jti = None
    if is_current:
        step.pending_since = now
        step.reminders_sent = 0
        step.last_reminded_at = None
        step.escalated_at = None
    bia.events.append(
        BiancaApprovalEvent(
            action="reassigned",
            role=step.role,
            actor_id=actor.id,
            note=clean_reason,
            from_user_id=previous_id,
            to_user_id=target.id,
        )
    )
    bia.updated_by_id = actor.id
    activity.record(
        "reassigned",
        bia,
        actor,
        role=step.role,
        from_name=previous.display_name if previous else None,
        to_name=target.display_name or target.username,
        note=activity.short(clean_reason),
    )
    db.session.flush()
    cfg = config.load(bia)
    title = _step_title(bia, step.role, cfg) or step.role
    sent = False
    target_err: str | None = None
    if target.email:
        actions = (
            email_action_buttons(bia, step, rotate=True)
            if is_current and not _is_participant(bia, target)
            else None
        )
        sent, target_err = _send_template_result(
            "reassigned_to",
            target.email,
            bia,
            cfg,
            f"/bianca/approval/{bia.id}",
            "Review Complete BIA in BCM Tools" if actions else "Open BIA Assessment",
            context={
                "step_title": title,
                "reason": clean_reason,
                "actor_name": actor.display_name or actor.username,
                "new_signer": target.display_name or target.username,
            },
            actions=actions,
        )
    else:
        target_err = "New signer has no email address."
    if not sent:
        _record_email_failure(
            bia,
            actor,
            [target.email] if target.email else [],
            role=step.role,
            to_name=target.display_name or target.username,
            error=target_err,
        )
    if previous and previous.email and previous.id != target.id:
        prev_sent, prev_err = _send_template_result(
            "reassigned_from",
            previous.email,
            bia,
            cfg,
            f"/bianca/approval/{bia.id}",
            "Open the BIA",
            context={
                "step_title": title,
                "reason": clean_reason,
                "actor_name": actor.display_name or actor.username,
                "new_signer": target.display_name or target.username,
            },
        )
        if not prev_sent:
            _record_email_failure(
                bia,
                actor,
                [previous.email],
                role=step.role,
                to_name=previous.display_name or previous.username,
                error=prev_err,
            )
    return bia, sent


def approve_on_behalf(
    bia: BiancaAssessment,
    actor: User,
    reason: str | None,
    filename: str | None,
    data: bytes,
) -> tuple[BiancaAssessment, bool]:
    """Approve the current step on behalf of its approver, with reason and evidence."""
    step = _bcm_step(bia, actor)
    clean_reason = (reason or "").strip()
    if not clean_reason:
        raise ValidationFailed(
            {"reason": "Say how the approver approved (e.g. by email on 12 Oct)."}
        )
    approver_id = step.user_id
    approver = db.session.get(User, approver_id) if approver_id else None
    if approver_id == actor.id:
        raise Conflict("You are the assigned signer of this step. Approve it normally instead.")
    if _is_participant(bia, approver):
        raise Conflict(
            "This step's approver created or coordinates this BIA and can't approve it."
            " Reassign the step to someone else first."
        )
    _lock_bia(bia.id)
    attachment = attachments.store_evidence(bia, actor, filename, data)
    _claim_step(
        step, approver_id, expected_status="pending", status="approved", action_token_jti=None
    )
    cfg = config.load(bia)
    now = now_utc()
    prev_status = bia.status
    step.status = "approved"
    step.decided_at = now
    step.decision_note = clean_reason
    step.on_behalf_by_id = actor.id
    step.action_token_jti = None
    bia.events.append(
        BiancaApprovalEvent(
            action="approved_on_behalf",
            role=step.role,
            actor_id=actor.id,
            note=f"{clean_reason} [Evidence: {attachment.filename}]",
            from_user_id=approver_id,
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
        bia.events.append(
            BiancaApprovalEvent(action="finalised", role=step.role, actor_id=actor.id)
        )
    bia.updated_by_id = actor.id
    activity.record(
        "approved_on_behalf",
        bia,
        actor,
        role=step.role,
        approver=approver.display_name if approver else None,
        attachment_name=attachment.filename,
        note=activity.short(clean_reason),
        status=prev_status,
    )
    if bia.status == "final":
        _complete_source_update(bia, actor, step.role)
        activity.record(
            "finalised",
            bia,
            actor,
            role=step.role,
            status_from=prev_status,
            status_to="final",
        )
    db.session.flush()
    title = _step_title(bia, step.role, cfg) or step.role
    if approver and approver.email:
        approver_sent, approver_err = _send_template_result(
            "approved_on_behalf",
            approver.email,
            bia,
            cfg,
            f"/bianca/approval/{bia.id}",
            "Open the BIA",
            context={
                "step_title": title,
                "reason": clean_reason,
                "actor_name": actor.display_name or actor.username,
                "approver_name": approver.display_name or approver.username,
            },
        )
        if not approver_sent:
            _record_email_failure(
                bia,
                actor,
                [approver.email],
                role=step.role,
                to_name=approver.display_name or approver.username,
                error=approver_err,
            )
    if following is not None:
        sent = notify_turn(bia, following, cfg)
    else:
        sent = _notify_owner(
            bia,
            f"{bia.ref_no or 'Your BIA'} is approved",
            [f"Every sign-off step approved {escape(bia.ref_no or 'the BIA')}: it is final now."],
            cfg,
            template_key="approved_final",
            context={"actor_name": actor.display_name or actor.username, "step_title": title},
        )
    return bia, sent


# --- email link approval / return (passwordless single-use confirmation) ---------------------


def _resolve_email_action(
    token: str,
    *,
    lock: bool = False,
    allowed_intents: tuple[str, ...] = ("approve", "reject"),
) -> tuple[BiancaAssessment, BiancaSignoff, User, str]:
    """Verify signed token, TTL, single-use JTI, active BIA state and current signer."""
    if not token:
        raise EmailActionError(400, "invalid", "Approval token is missing.")
    try:
        payload = _email_serializer().loads(token, max_age=EMAIL_ACTION_TTL_SECONDS)
    except SignatureExpired as exc:
        raise EmailActionError(
            410,
            "expired",
            "This approval link has expired (valid for 7 days). "
            "Sign in to BCM Tools to review and decide.",
        ) from exc
    except BadSignature as exc:
        raise EmailActionError(400, "invalid", "This approval link is invalid.") from exc

    if not isinstance(payload, dict):
        raise EmailActionError(400, "invalid", "This approval link is invalid.")
    jti = payload.get("jti")
    bia_id = payload.get("bia_id")
    role = payload.get("role")
    user_id = payload.get("user_id")
    intent = payload.get("intent")
    if (
        not isinstance(jti, str)
        or not jti
        or not isinstance(bia_id, int)
        or not isinstance(role, str)
        or not isinstance(user_id, int)
        or intent not in allowed_intents
    ):
        raise EmailActionError(400, "invalid", "This approval link is invalid.")

    stmt = db.select(BiancaAssessment).where(BiancaAssessment.id == bia_id)
    if lock:
        stmt = stmt.with_for_update()
    bia = db.session.scalar(stmt)
    if bia is None:
        raise EmailActionError(404, "not_found", "This BIA could not be found.")
    if bia.status != "in_approval":
        raise EmailActionError(
            409, "already_decided", "This BIA is no longer waiting for approval."
        )

    step = current_step(bia)
    if (
        step is None
        or bia.pending_role != role
        or step.role != role
        or step.status != "pending"
        or step.user_id != user_id
    ):
        raise EmailActionError(
            409,
            "step_changed",
            "This approval step has already been decided or reassigned to someone else.",
        )
    if not step.action_token_jti or not secrets.compare_digest(step.action_token_jti, jti):
        raise EmailActionError(
            409,
            "token_used",
            "This approval link has already been used or replaced by a newer link.",
        )

    signer = db.session.get(User, user_id)
    if (
        signer is None
        or not signer.is_active
        or "bianca.access" not in rbac.permission_codes(signer)
    ):
        raise EmailActionError(
            403,
            "signer_inactive",
            "Your account is no longer active or authorized for BIA approval.",
        )
    if _is_participant(bia, signer):
        raise EmailActionError(
            403,
            "signer_participant",
            "You created or coordinate this BIA, so you cannot approve or reject it."
            " Ask BCM to reassign the step.",
        )
    return bia, step, signer, intent


def export_from_email_action(token: str) -> tuple[BiancaAssessment, User]:
    """Verify an email-action/export token without consuming it so the signer can read Excel."""
    bia, _step, signer, _intent = _resolve_email_action(
        token, lock=False, allowed_intents=("approve", "reject", "export")
    )
    return bia, signer


def inspect_email_action(token: str) -> dict:
    """Validate an email action token and return the read-only BIA summary for confirmation."""
    bia, step, signer, intent = _resolve_email_action(token, lock=False)
    cfg = config.load(bia)
    is_last = _next_step(bia, step.role, cfg) is None
    raw_shortest = calc.shortest_mtd([fn.expected_mtd for fn in bia.functions], cfg)
    return {
        "intent": intent,
        "signer": {
            "id": signer.id,
            "name": signer.display_name or signer.username,
            "email": signer.email,
            "role": step.role,
            "role_title": _step_title(bia, step.role, cfg) or step.role,
        },
        "is_last_step": is_last,
        "assessment": {
            "id": bia.id,
            "ref_no": bia.ref_no or f"BIA-{bia.id}",
            "directorate": bia.directorate,
            "sub_directorate": bia.sub_directorate,
            "org_group": bia.org_group,
            "group_description": bia.group_description,
            "highest_category": calc.highest_category([fn.category for fn in bia.functions], cfg),
            "shortest_mtd": raw_shortest,
            "function_count": len(bia.functions),
            "functions": [
                {
                    "name": fn.name,
                    "category": fn.category,
                    "expected_mtd": fn.expected_mtd,
                    "suggested_mtd": fn.suggested_mtd,
                }
                for fn in bia.functions
            ],
            "submitted_by": (
                bia.created_by.display_name or bia.created_by.username if bia.created_by else None
            ),
            "submitted_at": bia.submitted_at.isoformat() + "Z" if bia.submitted_at else None,
            "pending_since": step.pending_since.isoformat() + "Z" if step.pending_since else None,
            "portal_url": f"/bianca/approval/{bia.id}",
        },
    }


def execute_email_action(token: str, *, action: str | None = None, note: str | None = None) -> dict:
    """Execute Approve or Return for changes from a verified email token (single-use)."""
    bia, step, signer, intent = _resolve_email_action(token, lock=True)
    chosen = action or intent
    if chosen not in ("approve", "reject"):
        raise ValidationFailed({"action": "Choose approve or reject."})
    clean_note = (note or "").strip() or None
    if chosen == "reject" and not clean_note:
        raise ValidationFailed({"note": "Say what has to change."})

    if chosen == "approve":
        _, email_sent = approve(bia, signer, clean_note, via="email")
    else:
        _, email_sent = reject(bia, signer, clean_note, via="email")

    # Annotate event log with [via email] without altering formal sign-off report decision_note.
    event_action = "approved" if chosen == "approve" else "rejected"
    event = next((ev for ev in reversed(bia.events) if ev.action == event_action), None)
    if event is not None:
        fallback_label = "Approved via email" if chosen == "approve" else "Returned via email"
        event.note = f"{clean_note} [via email]" if clean_note else fallback_label

    db.session.flush()
    cfg = config.load(bia)
    next_step_obj = current_step(bia)
    return {
        "action": chosen,
        "assessment_id": bia.id,
        "ref_no": bia.ref_no or f"BIA-{bia.id}",
        "org_group": bia.org_group,
        "status": bia.status,
        "pending_role": bia.pending_role,
        "next_step_title": _step_title(bia, bia.pending_role, cfg) if bia.pending_role else None,
        "next_signer_name": next_step_obj.name if next_step_obj else None,
        "portal_url": f"/bianca/approval/{bia.id}",
        "email_sent": email_sent,
    }
