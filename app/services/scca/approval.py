"""Sequential approval: submit → each sign-off step approves in order → final.

Only an approver's rejection (with a reason) returns the assessment to draft: once submitted,
the assessor and contributor can neither recall it nor comment on it. Every action is written
to `scca_approval_events`, and the next person is emailed. (Old histories may still show
"recalled" events from before recall was removed.)

Each pending step has a clock (`pending_since`) for the reminders and escalation
(services/scca/reminders.py). BCM (`scca.approval.manage`) can nudge the approver, hand the
step to someone else, or approve it on the approver's behalf with a reason and evidence; never
on an SCCA they assess or contribute to.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import UTC, datetime

from werkzeug.exceptions import Conflict, Forbidden

from ...errors import ValidationFailed
from ...extensions import db
from ...models import (
    SccaApprovalEvent,
    SccaAssessment,
    SccaAttachment,
    SccaComment,
    SccaSignoff,
    User,
)
from ...models.scca import (
    ATTACHMENT_MAX_BYTES,
    ATTACHMENT_TYPES,
    COMMENT_TABS,
    OPEN_COMMENT_TABS,
    RECOVERY_KIND_FIELDS,
    RECOVERY_KIND_LABELS,
)
from ..admin import applications
from . import access, activity, assessments, dr, notifications, scope, signers, windows
from . import config as scca_config
from .workdays import local, local_today

MAX_NOTE = 2_000


@dataclass
class Outcome:
    assessment: SccaAssessment
    email_sent: bool


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _signoff(assessment: SccaAssessment, role: str | None):
    return next((row for row in assessment.signoffs if row.role == role), None)


def _event(
    assessment: SccaAssessment,
    action: str,
    actor: User | None,
    role=None,
    note=None,
    *,
    from_user: User | None = None,
    to_user: User | None = None,
    attachment: SccaAttachment | None = None,
    **detail,
):
    assessment.events.append(
        SccaApprovalEvent(
            action=action,
            role=role,
            actor=actor,
            note=note,
            from_user=from_user,
            to_user=to_user,
            attachment=attachment,
            created_at=_now(),
        )
    )
    activity.log(action, assessment, actor, role=role, note=activity.short(note), **detail)


def _start_clock(row) -> None:
    """The step is now pending: its reminder clock starts from zero."""
    row.pending_since = _now()
    row.reminders_sent = 0
    row.last_reminded_at = None
    row.escalated_at = None


def _name(user: User | None) -> str | None:
    return (user.display_name or user.email) if user else None


def submit_problems(assessment: SccaAssessment) -> dict[str, str]:
    problems = {}
    missing = assessments.missing_header_fields(assessment)
    if missing:
        problems["application"] = "Complete the Application tab: " + ", ".join(missing) + "."
    override = assessments.override_problems(assessment)
    if override:
        problems["override"] = "Fix the upgrade/downgrade on Result and sign-off: " + " ".join(
            override.values()
        )
    cfg = scca_config.for_assessment(assessment)
    if scope.reason_kind(cfg, assessment.assessment_reason) == "new":
        if assessment.planned_go_live is None:
            problems["planned_go_live"] = "Enter the planned go-live date on the Application tab."
        elif assessment.planned_go_live < local_today():
            problems["planned_go_live"] = (
                "The planned go-live date has passed. Enter the new go-live date before submitting."
            )
    if assessment.calculated_at is None:
        count = len(assessment.formula_version.questions)
        problems["answers"] = f"Rate all {count} questions before submitting."
    else:
        unjustified = sorted(
            row.question.code for row in assessment.answers if not (row.justification or "").strip()
        )
        if unjustified:
            problems["answers"] = (
                "Write the justification of every rating: " + ", ".join(unjustified) + "."
            )
    incomplete = [
        f"{row.direction} {row.seq} ({row.system_name})"
        for row in assessment.interdependencies
        if not row.application_id
        or any(getattr(row, field) in (None, "") for field in assessments.INTERDEPENDENCY_REQUIRED)
    ]
    if incomplete:
        problems["interdependencies"] = (
            "Complete every upstream and downstream application (all fields but workaround and"
            " gaps): " + ", ".join(incomplete) + "."
        )
    missing_recovery = recovery_missing(assessment)
    if missing_recovery:
        problems["recovery"] = (
            "Complete the Recovery tab (every block but Regulatory requirements): "
            + "; ".join(missing_recovery)
            + "."
        )
    dr_problem = dr.submit_problem(assessment)
    if dr_problem:
        problems["dr_decision"] = dr_problem
    cfg = scca_config.for_assessment(assessment)
    assigned = {row.role for row in assessment.signoffs if row.user_id}
    missing = [
        step.title
        for step in cfg.steps
        if step.mandatory and step.signer_mode != "fixed" and step.code not in assigned
    ]
    if missing:
        problems["signoffs"] = (
            "Pick a user for every required sign-off step: " + ", ".join(missing) + "."
        )
    found, no_fixed = signers.fixed_signers(cfg)
    editors = access.editor_ids(assessment)
    own_roles = {row.role for row in access.own_signoffs(assessment)}
    own = [
        step.title for step in cfg.steps if step.signer_mode != "fixed" and step.code in own_roles
    ]
    if own:
        problems["own_signoffs"] = (
            "The assessor or contributor can't sign their own SCCA. Pick someone else for: "
            + ", ".join(own)
            + "."
        )
    own_fixed = [
        step.title for step in cfg.steps if step.code in found and found[step.code].id in editors
    ]
    if own_fixed:
        problems["own_fixed_signers"] = (
            "The fixed signer of " + ", ".join(own_fixed) + " assesses or contributes to this"
            " SCCA, and nobody signs their own SCCA. Change the contributor, or ask BCM to set"
            " another fixed signer in Administration > SCCA configuration > Sign-off steps."
        )
    if no_fixed:
        problems["fixed_signers"] = (
            "No fixed signer who can sign for: " + ", ".join(no_fixed) + ". Ask BCM to set one"
            " in Administration > SCCA configuration > Sign-off steps."
        )
    return problems


RECOVERY_LABELS = {
    "availability_sla": "Availability/SLA (%)",
    "mtd": "MTD (hours)",
    "rto": "RTO (hours)",
    "rpo": "RPO",
    "ha": "HA (Prod / DR)",
    "dr_capacity": "DR capacity (%)",
    "instance_type": "Instance",
    "dr_type": "DR type",
}
# The assessor's recovery blocks are required at submit, except the regulatory one ("leave blank
# if none"). The CIMBN block isn't the assessor's: it is the configured standard (empty where
# SCCA configuration > Formula doesn't set a value).
REQUIRED_RECOVERY_KINDS = ("current_it", "business", "final")


def recovery_missing(assessment: SccaAssessment) -> list[str]:
    """e.g. ["Business requirements: RTO (hours), RPO"] for the empty required fields."""
    rows = {row.kind: row for row in assessment.recovery_values}
    missing = []
    for kind in REQUIRED_RECOVERY_KINDS:
        row = rows.get(kind)
        empty = [
            RECOVERY_LABELS[field]
            for field in RECOVERY_KIND_FIELDS[kind]
            if row is None or getattr(row, field) in (None, "")
        ]
        if empty:
            missing.append(f"{RECOVERY_KIND_LABELS[kind]}: {', '.join(empty)}")
    return missing


def skipped_steps(assessment: SccaAssessment) -> set[str]:
    return {row.role for row in assessment.signoffs if row.skipped}


def submit(assessment: SccaAssessment, actor: User | None, roles: list[str]) -> Outcome:
    if not access.permissions(assessment, actor, roles).can_submit:
        raise Forbidden()
    windows.ensure_editable(assessment)
    problems = submit_problems(assessment)
    if problems:
        raise ValidationFailed(problems)
    _claim_assessment(assessment, "draft", "in_approval")
    dr.apply_to(assessment)  # the decision is frozen with the submission

    cfg = scca_config.for_assessment(assessment)
    signers.apply_fixed(assessment, cfg)
    rows = {row.role: row for row in assessment.signoffs}
    steps = set(cfg.step_codes)
    for row in list(assessment.signoffs):
        if row.role not in steps:
            assessment.signoffs.remove(row)  # a step the SCCA's version no longer has
    for step in cfg.steps:
        # An optional step without a signer is skipped: "Not required" on the reports.
        if not step.mandatory and (rows.get(step.code) is None or not rows[step.code].user_id):
            row = rows.get(step.code)
            if row is None:
                row = SccaSignoff(role=step.code)
                assessment.signoffs.append(row)
                rows[step.code] = row
            row.skipped = True
        elif step.code in rows:
            rows[step.code].skipped = False
    for row in assessment.signoffs:
        row.status = None if row.skipped else "pending"
        row.decided_at, row.decision_note = None, None
        row.on_behalf_by_id, row.attachment_id = None, None
        row.pending_since, row.reminders_sent = None, 0
        row.last_reminded_at, row.escalated_at = None, None
    assessment.status = "in_approval"
    assessment.pending_role = cfg.next_step(None, skipped_steps(assessment))
    _start_clock(_signoff(assessment, assessment.pending_role))
    assessment.submitted_at = _now()
    assessment.finalised_at = None
    assessment.updated_by = actor
    _event(assessment, "submitted", actor)
    db.session.commit()
    approver = _signoff(assessment, assessment.pending_role).user
    return Outcome(assessment, notifications.your_turn(assessment, approver, actor))


def approve(assessment: SccaAssessment, actor: User | None, note: str | None) -> Outcome:
    row = _current_step(assessment, actor)
    _claim_step(row, row.user_id, status="approved")
    row.status, row.decided_at, row.decision_note = "approved", _now(), _clean(note)
    _event(assessment, "approved", actor, row.role, row.decision_note)
    return _advance(assessment, row, actor)


def _advance(assessment: SccaAssessment, row, actor: User | None) -> Outcome:
    """After a step is approved: on to the next step, or final after the last one."""
    cfg = scca_config.for_assessment(assessment)
    following = cfg.next_step(row.role, skipped_steps(assessment))
    if following is None:
        assessment.status = "final"
        assessment.pending_role = None
        assessment.finalised_at = _now()
        _event(assessment, "finalised", None)
        applications.apply_final(assessment, actor)
        db.session.commit()
        return Outcome(assessment, notifications.finalised(assessment))

    assessment.pending_role = following
    _start_clock(_signoff(assessment, following))
    db.session.commit()
    approver = _signoff(assessment, following).user
    return Outcome(assessment, notifications.your_turn(assessment, approver, actor))


# --- BCM: nudge, reassign, approve on behalf -------------------------------------------------


def _bcm_step(assessment: SccaAssessment, actor: User | None):
    """The current step, for a BCM action: not on an SCCA the actor assesses or edits."""
    if assessment.status != "in_approval":
        raise Conflict("This assessment is not waiting for approval.")
    if access.is_editor(assessment, actor):
        raise Forbidden("You assess or contribute to this SCCA, so you cannot act on its approval.")
    return _signoff(assessment, assessment.pending_role)


def nudge(assessment: SccaAssessment, actor: User | None) -> Outcome:
    """Remind the current approver now. Counts as a reminder; once per step per day."""
    if assessment.status != "in_approval":
        raise Conflict("This assessment is not waiting for approval.")
    row = _signoff(assessment, assessment.pending_role)
    now = _now()
    if row.last_reminded_at and local(row.last_reminded_at).date() == local(now).date():
        raise Conflict("The approver was already reminded today. Try again tomorrow.")
    row.reminders_sent = (row.reminders_sent or 0) + 1
    row.last_reminded_at = now
    _event(assessment, "nudged", actor, row.role, to_user=row.user, approver=_name(row.user))
    db.session.commit()
    return Outcome(assessment, notifications.nudge(assessment, row.user, actor))


def reassign(
    assessment: SccaAssessment, actor: User | None, user_id: int, reason: str | None
) -> Outcome:
    """Hand the current step to another user (e.g. the approver is on leave)."""
    row = _bcm_step(assessment, actor)
    reason = _clean(reason)
    if not reason:
        raise ValidationFailed({"reason": "Say why the step moves to someone else."})
    target = db.session.get(User, user_id)
    if target is None:
        raise ValidationFailed({"user_id": "Unknown user."})
    if target.id == row.user_id:
        raise ValidationFailed({"user_id": "This user already holds the step."})
    problem = signers.signer_problem(scca_config.for_assessment(assessment).step(row.role), target)
    if problem:
        raise ValidationFailed({"user_id": problem})
    if access.is_editor(assessment, target):
        raise ValidationFailed(
            {"user_id": "The assessor or contributor cannot approve their own SCCA."}
        )
    previous = row.user
    _claim_step(row, row.user_id, user_id=target.id)
    signers.fill(row, target)
    row.status = "pending"
    _start_clock(row)
    _event(
        assessment,
        "reassigned",
        actor,
        row.role,
        reason,
        from_user=previous,
        to_user=target,
        from_name=_name(previous),
        to_name=_name(target),
    )
    db.session.commit()
    sent = notifications.reassigned(assessment, row.role, target, previous, actor, reason)
    return Outcome(assessment, sent)


def store_attachment(
    assessment: SccaAssessment,
    actor: User | None,
    filename: str,
    data: bytes,
    purpose: str = "on_behalf_evidence",
) -> SccaAttachment:
    """Check an evidence file by its content (not only its name) and keep it with the SCCA."""
    if not data:
        raise ValidationFailed({"file": "Attach the evidence (the approver's email or memo)."})
    if len(data) > ATTACHMENT_MAX_BYTES:
        raise ValidationFailed({"file": "Use a file of 10 MB or less."})
    content_type = sniff(data, filename)
    if content_type is None:
        raise ValidationFailed({"file": "Use a PDF, PNG, JPG, Outlook .msg or .eml file."})
    attachment = SccaAttachment(
        purpose=purpose,
        filename=(filename or f"evidence.{ATTACHMENT_TYPES[content_type]}")[-255:],
        content_type=content_type,
        size=len(data),
        sha256=hashlib.sha256(data).hexdigest(),
        data=data,
        uploaded_by=actor,
        created_at=_now(),
    )
    attachment.assessment_id = assessment.id
    db.session.add(attachment)
    db.session.flush()
    return attachment


def sniff(data: bytes, filename: str | None) -> str | None:
    """The file's real type, from its first bytes."""
    head = data[:8]
    if head.startswith(b"%PDF-"):
        return "application/pdf"
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if head.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if head.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1") and (filename or "").lower().endswith(
        ".msg"
    ):
        return "application/vnd.ms-outlook"
    if (filename or "").lower().endswith(".eml"):
        text = data[:4096].decode("utf-8", "replace").lower()
        if any(
            line.startswith(("from:", "subject:", "received:", "date:"))
            for line in text.splitlines()
        ):
            return "message/rfc822"
    return None


def approve_on_behalf(
    assessment: SccaAssessment,
    actor: User | None,
    reason: str | None,
    filename: str,
    data: bytes,
) -> Outcome:
    """Approve the current step for its approver, with a reason and evidence."""
    row = _bcm_step(assessment, actor)
    reason = _clean(reason)
    if not reason:
        raise ValidationFailed(
            {"reason": "Say how the approver approved (e.g. by email on 12 Oct)."}
        )
    if row.user_id in access.editor_ids(assessment):
        raise Conflict(
            "This step's approver assesses or contributes to this SCCA and can't approve it."
            " Reassign the step to someone else first."
        )
    attachment = store_attachment(assessment, actor, filename, data)
    _claim_step(row, row.user_id, status="approved")
    approver = row.user
    row.status, row.decided_at, row.decision_note = "approved", _now(), reason
    row.on_behalf_by = actor
    row.attachment = attachment
    _event(
        assessment,
        "approved_on_behalf",
        actor,
        row.role,
        reason,
        from_user=approver,
        attachment=attachment,
        approver=_name(approver),
        attachment_name=attachment.filename,
        attachment_sha256=attachment.sha256,
    )
    notifications.approved_on_behalf(assessment, row.role, approver, actor, reason)
    return _advance(assessment, row, actor)


def reject(assessment: SccaAssessment, actor: User | None, note: str | None) -> Outcome:
    note = _clean(note)
    if not note:
        raise ValidationFailed({"note": "Give a reason for the rejection."})
    row = _current_step(assessment, actor)
    _claim_step(row, row.user_id, status="rejected")
    row.status, row.decided_at, row.decision_note = "rejected", _now(), note
    _event(assessment, "rejected", actor, row.role, note)
    assessment.status = "draft"
    assessment.pending_role = None
    db.session.commit()
    return Outcome(assessment, notifications.rejected(assessment, actor, row.role, note))


def add_comment(
    assessment: SccaAssessment, actor: User | None, roles: list[str], tab: str, body: str
) -> SccaComment:
    if tab not in COMMENT_TABS:
        raise ValidationFailed({"tab": f"Must be one of: {', '.join(COMMENT_TABS)}."})
    if assessment.status != "in_approval":
        raise Conflict("Comments can be added while the assessment is in approval.")
    if access.is_editor(assessment, actor):
        raise Forbidden(
            "You assess or contribute to this SCCA, so you can read the review comments"
            " but not add them."
        )
    allowed = access.permissions(assessment, actor, roles).comment_tabs
    if not allowed:
        raise Forbidden()
    if tab not in allowed:
        raise Forbidden()
    text = _clean(body)
    if not text:
        raise ValidationFailed({"body": "Write a comment."})
    comment = SccaComment(
        tab=tab, body=text, author=actor, author_role=_author_role(assessment, actor, tab)
    )
    comment.created_at = _now()
    assessment.comments.append(comment)
    activity.log(
        "comment_added",
        assessment,
        actor,
        tab=tab,
        role=comment.author_role,
        note=activity.short(text),
    )
    db.session.commit()
    return comment


def _author_role(assessment: SccaAssessment, actor: User | None, tab: str) -> str | None:
    if tab not in OPEN_COMMENT_TABS:
        return assessment.pending_role  # the step that comments on every tab
    signer = access.signoff_roles(assessment, actor)
    if assessment.pending_role in signer:
        return assessment.pending_role
    if signer:
        return signer[0]
    if access.is_assessor(assessment, actor):
        return "assessor"
    if access.is_editor(assessment, actor):
        return "contributor"
    return "admin"


def _current_step(assessment: SccaAssessment, actor: User | None):
    if assessment.status != "in_approval":
        raise Conflict("This assessment is not waiting for approval.")
    if not access.is_pending_approver(assessment, actor):
        raise Forbidden()
    if access.is_editor(assessment, actor):
        raise Forbidden(
            "You assess or contribute to this SCCA, so you can't sign it. BCM can reassign"
            " the step."
        )
    return _signoff(assessment, assessment.pending_role)


STALE = "Someone else acted on this step at the same time. Reload the SCCA and try again."


def _claim_step(row: SccaSignoff, signer_id: int | None, /, **values) -> None:
    """Take the pending step for one decision (approve, reject, reassign, approve on behalf)
    with a single UPDATE that only matches while the step is still pending with the signer this
    request saw. Two requests at once (a double click, an approval while BCM reassigns) can't
    both win: the database lets one through and the other matches nothing (409)."""
    claimed = db.session.execute(
        db.update(SccaSignoff)
        .where(
            SccaSignoff.id == row.id,
            SccaSignoff.status == "pending",
            SccaSignoff.user_id == signer_id,
        )
        .values(**values)
        .execution_options(synchronize_session=False)
    )
    if claimed.rowcount != 1:  # type: ignore[attr-defined]
        db.session.rollback()
        raise Conflict(STALE)


def _claim_assessment(assessment: SccaAssessment, from_status: str, to_status: str) -> None:
    """The same for the SCCA itself (submit): only one request moves it out of `from_status`."""
    claimed = db.session.execute(
        db.update(SccaAssessment)
        .where(SccaAssessment.id == assessment.id, SccaAssessment.status == from_status)
        .values(status=to_status)
        .execution_options(synchronize_session=False)
    )
    if claimed.rowcount != 1:  # type: ignore[attr-defined]
        db.session.rollback()
        raise Conflict(STALE)


def _clean(text: str | None) -> str | None:
    text = (text or "").strip()
    return text[:MAX_NOTE] or None
