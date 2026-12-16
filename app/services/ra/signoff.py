"""The RA sign-off workflow.

draft --submit--> in_signoff --approve (each role, in order)--> approved
             <--return (with a comment)--

- The steps, their order and who picks each signer come from the RA's configuration version
  (texts.steps, set in RA configuration like SCCA's): the LIC or LICOM picked on the Details
  tab, a signer chosen on the Sign-off tab, a default signer filled in on a new RA, or a fixed
  signer put on the step at Submit (signers.py).
- Submitting needs a complete assessment (every hazard rated without open issues) and a signer
  for every required step; an optional step without a signer is skipped. It locks the
  assessment and clears earlier approvals.
- Only the signer of the current step approves it; the next step with a signer is then up.
  The last approval makes the assessment approved.
- BCM (ra.manage), as SCCA's BCM board: changes the signer of the waiting step (with a reason;
  the new signer is emailed and the reminder clock starts again), or approves the step on the
  signer's behalf when they approved outside BCM Tools (with a reason and the evidence, their
  email or memo, kept with the RA; the signer is emailed).
- The current signer (or someone with ra.manage) can reject it back to draft with a comment
  (Need revision); ra.manage can also reopen a final assessment, back to draft with a comment.
  Both are a "returned" event: a reopen has no step (texts.is_reopen). Approvals start
  over after the next submission.
"""

import hashlib
from datetime import UTC, date, datetime

from werkzeug.exceptions import Forbidden

from ...errors import ValidationFailed
from ...extensions import db
from ...models import RaAssessment, RaAttachment, RaSignoff, RaSignoffEvent, User
from ...models.ra import TEAM_SIGNER_MODES
from ...models.scca import ATTACHMENT_MAX_BYTES, ATTACHMENT_TYPES
from ...schemas.ra.types import phone_problem
from ..common import reject_duplicates
from ..scca.approval import sniff
from ..scca.workdays import local_today
from . import activity, notifications, signers, texts, windows
from .access import is_manager

LOCKED = {
    "in_signoff": "This assessment is in sign-off. The current signer can return it for changes.",
    "approved": "This assessment is approved and can no longer be changed.",
}


class NotAllowed(Exception):
    """The user may not take this sign-off action (403)."""


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def building_pending(assessment: RaAssessment) -> bool:
    """The RA's building is new and waiting for approval: its version's building_pending steps
    sign too. A draft follows the building as it is now; at Submit this is kept on the RA
    (`building_pending`) until the RA is returned."""
    if assessment.status != "draft":
        return bool(assessment.building_pending)
    location = assessment.location
    return location is not None and is_new_and_waiting(location)


def is_new_and_waiting(location) -> bool:
    return location.approval_status == "pending" and location.approval_action != "deactivate"


def steps_of(assessment: RaAssessment) -> list[texts.Step]:
    """The steps that sign this RA, in order. While a new RA is built (no building attached
    yet) every step of its version, so its signers can be filled in."""
    if assessment.status == "draft" and assessment.location is None:
        return texts.steps(assessment.formula_version)
    return texts.steps_when(assessment.formula_version, building_pending(assessment))


def roles_of(assessment: RaAssessment) -> tuple[str, ...]:
    """The step codes of the assessment's version, in approval order."""
    return tuple(step.code for step in steps_of(assessment))


TEAM_NAMES = {"lic": "lic", "licom": "licom"}
# The workbook's LICOM (NRSOH) step: its signer is never the assessor, also when RA
# configuration lets the assessor pick it on Sign-off (chosen or default) instead of following
# the Details tab.
LICOM_STEP = "reviewed_by"


def is_licom_step(step: texts.Step) -> bool:
    return step.signer_mode == "licom" or step.code == LICOM_STEP


def ensure_draft(assessment: RaAssessment) -> None:
    """A draft that may be changed: not in sign-off or approved, and not past its assessment
    window (409). A rejected draft (Need revision) may be changed straight away, as SCCA's."""
    if assessment.status != "draft":
        raise ValidationFailed({"status": LOCKED[assessment.status]})
    windows.ensure_editable(assessment)


def mark_changed(assessment: RaAssessment, user: User | None) -> None:
    """A change to a rejected draft's content was saved: Need revision becomes In revision, as
    SCCA's (`scca/revision.py`). Signer changes and comments are not content changes. The first
    change is kept in `revision_accepted_at` / `_by` (the column of the former Accept revision)."""
    if not needs_acceptance(assessment):
        return
    assessment.revision_accepted_at = _now()
    assessment.revision_accepted_by = user
    activity.record("revision_started", user, assessment)


def needs_acceptance(assessment: RaAssessment) -> bool:
    """Need revision: an approver rejected the RA and no change to it has been saved since."""
    return (
        assessment.status == "draft"
        and assessment.returned_at is not None
        and assessment.revision_accepted_at is None
    )


def revision_state(assessment: RaAssessment | None) -> str | None:
    """need_revision (rejected, no change saved since), in_revision (a change saved since), or
    None for an RA that isn't a rejected draft. As SCCA's."""
    if assessment is None or assessment.status != "draft" or assessment.returned_at is None:
        return None
    return "in_revision" if assessment.revision_accepted_at is not None else "need_revision"


def assessor_of(assessment: RaAssessment) -> User | None:
    """Who made the RA (also its LIC)."""
    return assessment.created_by or assessment.lic_user


def can_accept_revision(assessment: RaAssessment, user: User | None) -> bool:
    """Kept for older screens: the assessor may still start the revision without a change. The
    screens now start it by saving a change, as SCCA's."""
    return bool(
        user is not None
        and needs_acceptance(assessment)
        and user.id in {assessment.created_by_id, assessment.lic_user_id} - {None}
    )


def accept_revision(assessment: RaAssessment, user: User | None) -> None:
    """The assessor accepts the return: In revision, editable, no more reminders."""
    if not needs_acceptance(assessment):
        raise ValidationFailed({"status": "There is no revision to accept."})
    if not can_accept_revision(assessment, user):
        raise NotAllowed
    assessment.revision_accepted_at = _now()
    assessment.revision_accepted_by = user
    _event(assessment, "accepted", None, user, None)
    activity.record("revision_accepted", user, assessment)
    db.session.commit()


def signoff(assessment: RaAssessment, role: str) -> RaSignoff | None:
    return next((row for row in assessment.signoffs if row.role == role), None)


def assign(assessment: RaAssessment, items, user: User | None = None) -> None:
    """Set who signs each step sent; the designation is the signer's job title. Draft only.
    The LIC, LICOM and fixed steps are not picked here. A LICOM step's signer, when picked here,
    is changed only by the assessor (`user`; None: the RA being made, by its assessor)."""
    ensure_draft(assessment)
    reject_duplicates("signoffs", [item.role for item in items])
    kind = assessment.formula_version.kind
    steps = {step.code: step for step in steps_of(assessment)}
    errors = {}
    picked = {}
    for item in items:
        step = steps.get(item.role)
        current = signoff(assessment, item.role)
        if (
            user is not None
            and step is not None
            and step.signer_mode not in TEAM_NAMES
            and is_licom_step(step)
            and "signer_id" in item.model_fields_set
            and item.signer_id != _signer_id(current)
            and not is_assessor(assessment, user)
        ):
            licom = texts.team_name(kind, "licom")
            raise Forbidden(f"Only the assessor can change the {licom}.")
        if step is None:
            errors[f"signoffs.{item.role}"] = "Not a sign-off step of this assessment."
        elif step.signer_mode in TEAM_NAMES:
            member = texts.team_name(kind, TEAM_NAMES[step.signer_mode])
            errors[f"signoffs.{item.role}"] = f"Signed by the {member}: change the {member}."
        elif step.signer_mode == "fixed":
            errors[f"signoffs.{item.role}"] = (
                "Signed by the fixed signer BCM sets in RA configuration."
            )
        elif item.signer_id is not None:
            picked[item.role] = db.session.get(User, item.signer_id)
            problem = signers.step_problem(step, picked[item.role], kind)
            if (
                problem is None
                and is_licom_step(step)
                and item.signer_id in assessor_ids(assessment)
            ):
                problem = licom_assessor_problem(kind)
            if problem:
                errors[f"signoffs.{item.role}.signer_id"] = problem
    if errors:
        raise ValidationFailed(errors)

    for item in items:
        row = signoff(assessment, item.role)
        if row is None:
            row = RaSignoff(role=item.role)
            assessment.signoffs.append(row)
        if "signer_id" in item.model_fields_set:
            step = steps[item.role]
            chosen = picked.get(item.role)
            if is_licom_step(step) and chosen is not None:
                # A LICOM step picked here is the LICOM of the Details tab too.
                set_licom(assessment, chosen)
            else:
                _set_signer(row, picked.get(item.role))


def _signer_id(row: RaSignoff | None) -> int | None:
    """Who signs a step now (also before a flush)."""
    if row is None:
        return None
    return row.signer.id if row.signer is not None else row.signer_id


def _set_signer(row: RaSignoff, signer: User | None) -> None:
    row.signer = signer
    row.name = signer.display_name if signer else None
    row.designation = signer.job_title if signer else None


def team_step(assessment: RaAssessment, role: str | None) -> dict | None:
    """What a step is for the reassign dialog: `kind` is "lic" (signed by the assessor, never
    reassigned) or "licom" (signs as the LICOM of Details: reassigning it changes the LICOM),
    `number` its place in the sign-off list. None for any other step."""
    for index, step in enumerate(steps_of(assessment), start=1):
        if step.code != role:
            continue
        if step.signer_mode == "lic":
            return {"kind": "lic", "number": index}
        if is_licom_step(step):
            return {"kind": "licom", "number": index}
    return None


def set_licom(assessment: RaAssessment, user: User) -> None:
    """The one place the LICOM changes after the first save: the LICOM on Details and the
    LICOM step's signer are one person, so both change together. Their mobile number is the one
    in their profile, empty when it has none (it is then asked for before the next Submit)."""
    assessment.licom_user = user
    assessment.licom_name = user.display_name or user.email
    mobile = user.mobile_phone
    assessment.licom_phone = mobile if mobile and not phone_problem(mobile) else None
    for step in steps_of(assessment):
        if is_licom_step(step):
            row = signoff(assessment, step.code)
            if row is None:
                row = RaSignoff(role=step.code)
                assessment.signoffs.append(row)
            _set_signer(row, user)


def follow_team(assessment: RaAssessment) -> None:
    """The LIC and LICOM steps are signed by the LIC and LICOM of the Details tab: whenever the
    RA is a draft, and again when it is returned. The LICOM step is the workbook's Reviewed by
    even when RA configuration lets it be picked on Sign-off: it signs as the LICOM."""
    for step in steps_of(assessment):
        member = TEAM_SIGNER_MODES.get(step.signer_mode)
        if member is None and is_licom_step(step):
            member = "licom_user"
        user = getattr(assessment, member) if member else None
        if user is None:
            continue  # an older assessment without a picked user keeps its signer
        row = signoff(assessment, step.code)
        if row is None:
            row = RaSignoff(role=step.code)
            assessment.signoffs.append(row)
        if row.signer is not user:
            _set_signer(row, user)


def copy_signers(assessment: RaAssessment, source: RaAssessment) -> None:
    """Keep last cycle's signers of the chosen and default steps; their approvals don't carry
    over. The LIC, LICOM and fixed steps take their signer from the new RA."""
    steps = {step.code: step for step in steps_of(assessment)}
    for row in source.signoffs:
        step = steps.get(row.role)
        if step is None or step.signer_mode not in ("chosen", "default") or row.signer is None:
            continue
        copy = RaSignoff(role=row.role, signer=row.signer, name=row.signer.display_name)
        copy.designation = row.signer.job_title
        assessment.signoffs.append(copy)


def prefill(assessment: RaAssessment) -> None:
    """A new RA: the live default and fixed signers of its version. A default LICOM step whose
    default signer is the assessor is left for them to pick."""
    steps = steps_of(assessment)
    signers.prefill(assessment, steps, assessment.formula_version.kind)
    mine = assessor_ids(assessment)
    for step in steps:
        row = signoff(assessment, step.code)
        if (
            is_licom_step(step)
            and step.signer_mode == "default"
            and row is not None
            and row.signer is not None
            and row.signer.id in mine
        ):
            _set_signer(row, None)


def _signed(assessment: RaAssessment, code: str) -> bool:
    row = signoff(assessment, code)
    return row is not None and row.signer is not None


def signing_order(assessment: RaAssessment) -> list[str]:
    """The steps that sign, in order: an optional step without a signer is skipped."""
    return [step.code for step in steps_of(assessment) if _signed(assessment, step.code)]


def submit(assessment: RaAssessment, complete: bool, user: User | None) -> None:
    ensure_draft(assessment)
    errors = {}
    if not complete:
        errors["status"] = "Rate every hazard without open issues before submitting."
    if problem := location_problem(assessment):
        errors["location_id"] = problem
    if problem := assessment_date_problem(assessment.assessment_date):
        errors["assessment_date"] = problem
    follow_team(assessment)  # the step and Details never differ
    steps = steps_of(assessment)
    if problem := licom_problem(assessment):
        errors["licom_user_id"] = problem
    if assessment.licom_user_id and not (assessment.licom_phone or "").strip():
        licom = texts.team_name(assessment.formula_version.kind, "licom")
        errors["licom_phone"] = f"Add the {licom}'s mobile number."
    mine = assessor_ids(assessment)
    for step in steps:
        row = signoff(assessment, step.code)
        if step.signer_mode == "licom":  # signed by the LICOM of the Details tab
            signer = assessment.licom_user_id
        else:
            signer = row and (row.signer.id if row.signer is not None else row.signer_id)
        if is_licom_step(step) and signer in mine:
            errors[f"signoffs.{step.code}"] = licom_assessor_problem(
                assessment.formula_version.kind
            )
    errors.update(signers.apply_fixed(assessment, steps, assessment.formula_version.kind))
    for step in steps:
        if step.mandatory and f"signoffs.{step.code}" not in errors:
            if not _signed(assessment, step.code):
                errors[f"signoffs.{step.code}"] = "Choose who signs this step."
    order = signing_order(assessment)
    if not order and "status" not in errors:
        errors["signoffs"] = "Choose who signs at least one step."
    if errors:
        raise ValidationFailed(errors)

    for row in assessment.signoffs:
        _clear_approval(row)
    assessment.building_pending = building_pending(assessment)
    assessment.status = "in_signoff"
    assessment.current_signoff_role = order[0]
    assessment.submitted_at = _now()
    assessment.submitted_by = user
    assessment.approved_at = None
    assessment.returned_at = assessment.returned_by = assessment.returned_comment = None
    assessment.revision_accepted_at = assessment.revision_accepted_by = None
    assessment.revision_reminded_at = None
    _event(assessment, "submitted", None, user, None)
    activity.record("assessment_submitted", user, assessment, next_step=order[0])
    db.session.commit()


def assessment_date_problem(value: date | None, today: date | None = None) -> str | None:
    """BCM's rule (Dec 2026), RA and RA Branch, every reason: the assessment date is this year
    (WIB) up to today, no future date and nothing before 1 January. Checked where a person sets
    the date (New assessment, Details, Import from Excel) and on submit, so a draft kept with a
    date outside the range is fixed before it is sent."""
    if value is None:
        return None
    today = today or local_today()
    if value > today or value.year < today.year:
        return f"Pick a date from 1 January {today.year} to today."
    return None


def assessor_ids(assessment: RaAssessment) -> set[int]:
    """The assessor: the person who made the RA, who is its LIC (also before a flush)."""
    people = (assessment.created_by, assessment.lic_user)
    found = {person.id for person in people if person is not None and person.id is not None}
    return found | {
        person_id
        for person_id in (assessment.created_by_id, assessment.lic_user_id)
        if person_id is not None
    }


def licom_assessor_problem(kind: str) -> str:
    licom = texts.team_name(kind, "licom")
    return f"The {licom} must be someone other than the assessor."


def licom_problem(assessment: RaAssessment) -> str | None:
    """Why the RA's LICOM (NRSOH) stops it being submitted: they are its assessor, as on a
    draft from before the rule. None when they are someone else (or not picked yet)."""
    licom = assessment.licom_user_id or (assessment.licom_user and assessment.licom_user.id)
    if licom and licom in assessor_ids(assessment):
        return licom_assessor_problem(assessment.formula_version.kind)
    return None


def location_problem(assessment: RaAssessment) -> str | None:
    """Why the RA's building stops it being submitted: inactive, rejected, or new and waiting
    for approval when the RA's version has no step for that (RA configuration > Sign-off
    steps). None when it may be submitted."""
    location = assessment.location
    if location is None:
        return None
    noun = "branch" if location.kind == "branch" else "building"
    if not location.is_active:
        return f"The {noun} is inactive, so this RA can't be submitted."
    if location.approval_status == "rejected":
        return f"The {noun} was rejected. Fix it and submit it for approval first."
    if is_new_and_waiting(location) and not texts.has_pending_step(assessment.formula_version):
        return f"The {noun} is waiting for approval. Submit this RA once someone approves it."
    return None


def can_approve(assessment: RaAssessment, user: User | None, permissions=None) -> bool:
    """The signer of the waiting step approves it (BCM approves on their behalf instead)."""
    row = awaiting(assessment)
    return user is not None and row is not None and row.signer_id == user.id


def is_assessor(assessment: RaAssessment, user: User | None) -> bool:
    """The user made the RA (its creator), as SCCA's Assessor."""
    return user is not None and assessment.created_by_id == user.id


def can_act_for_signer(assessment: RaAssessment, user: User | None, permissions) -> bool:
    """BCM changes the signer of the waiting step or approves it on the signer's behalf, but
    not on an RA they made (as SCCA's): its assessor cannot approve it for someone else."""
    kind = assessment.formula_version.kind
    return (
        user is not None
        and awaiting(assessment) is not None
        and is_manager(permissions, kind)
        and not is_assessor(assessment, user)
    )


def can_return(assessment: RaAssessment, user: User | None, permissions) -> bool:
    if assessment.status == "approved":
        return user is not None and is_manager(permissions, assessment.formula_version.kind)
    return can_approve(assessment, user) or can_act_for_signer(assessment, user, permissions)


def approve(assessment, comment: str | None, user: User | None, permissions) -> None:
    if not can_approve(assessment, user, permissions):
        raise NotAllowed
    row = signoff(assessment, assessment.current_signoff_role)
    now = _record_approval(assessment, row, user, comment)
    _event(assessment, "approved", row.role, user, comment)
    _advance(assessment, now)
    activity.record(
        "step_approved",
        user,
        assessment,
        step=row.role,
        comment=comment,
        final=(assessment.status == "approved") or None,
    )
    db.session.commit()


def _clean(text: str | None) -> str:
    return (text or "").strip()


def _waiting_step(assessment: RaAssessment, actor: User | None, permissions) -> RaSignoff:
    if is_assessor(assessment, actor):
        raise Forbidden("You are the assessor of this RA, so you cannot act on its sign-off.")
    if not can_act_for_signer(assessment, actor, permissions):
        raise NotAllowed
    return awaiting(assessment)


def change_signer(
    assessment: RaAssessment, actor: User | None, user_id: int | None, reason: str | None,
    permissions,
) -> bool:  # fmt: skip
    """Hand the waiting step to another user (e.g. the signer is on leave). Returns whether
    the email to the new signer was sent."""
    row = _waiting_step(assessment, actor, permissions)
    errors = {}
    kind = assessment.formula_version.kind
    step = texts.step(assessment.formula_version, row.role)
    licom_step = step is not None and is_licom_step(step)
    target = db.session.get(User, user_id) if user_id else None
    if step is not None and step.signer_mode == "lic":
        # The assessor is the LIC and signs this step: nobody else takes it.
        errors["user_id"] = (
            f"The assessor signs this step as the {texts.team_name(kind, 'lic')}. "
            "It can't be reassigned."
        )
    elif target is None:
        errors["user_id"] = "Pick the new signer."
    elif target.id == row.signer_id:
        errors["user_id"] = "This user already signs the step."
    elif licom_step and target.id in assessor_ids(assessment):
        errors["user_id"] = licom_assessor_problem(kind)
    elif problem := signers.step_problem(step, target, kind):
        errors["user_id"] = problem.replace("Choose", "Pick")
    reason = _clean(reason)
    if not reason:
        errors["reason"] = "Say why the step moves to someone else."
    if errors or target is None:
        raise ValidationFailed(errors)
    previous = row.signer
    if licom_step:
        # The LICOM on Details changes with the step, in this same transaction.
        set_licom(assessment, target)
    else:
        _set_signer(row, target)
    # The reminder clock starts again for the new signer.
    row.reminders_sent, row.last_reminded_at, row.escalated_at = 0, None, None
    _event(assessment, "reassigned", row.role, actor, reason, for_user=previous, to_user=target)
    activity.record(
        "signer_changed",
        actor,
        assessment,
        role=row.role,
        **{"from": previous.display_name if previous else None},
        to=target.display_name,
        reason=reason,
    )
    db.session.commit()
    return notifications.signer_changed(assessment, target, previous, actor, reason)


def store_attachment(
    assessment: RaAssessment, actor: User | None, filename: str, data: bytes
) -> RaAttachment:
    """Check the evidence by its content (not only its name) and keep it with the RA."""
    if not data:
        raise ValidationFailed({"file": "Attach the evidence: the signer's email or memo."})
    if len(data) > ATTACHMENT_MAX_BYTES:
        raise ValidationFailed({"file": "Use a file of 10 MB or less."})
    content_type = sniff(data, filename)
    if content_type is None:
        raise ValidationFailed({"file": "Use a PDF, PNG, JPG, Outlook .msg or .eml file."})
    attachment = RaAttachment(
        assessment_id=assessment.id,
        purpose="on_behalf_evidence",
        filename=(filename or f"evidence.{ATTACHMENT_TYPES[content_type]}")[-255:],
        content_type=content_type,
        size=len(data),
        sha256=hashlib.sha256(data).hexdigest(),
        data=data,
        uploaded_by=actor,
        created_at=_now(),
    )
    db.session.add(attachment)
    db.session.flush()
    return attachment


def approve_on_behalf(
    assessment: RaAssessment, actor: User | None, reason: str | None, filename: str,
    data: bytes, permissions,
) -> bool:  # fmt: skip
    """Approve the waiting step for its signer, who approved outside BCM Tools, with a reason
    and the evidence. Returns whether the email to the signer was sent."""
    row = _waiting_step(assessment, actor, permissions)
    if actor is not None and row.signer_id == actor.id:
        raise ValidationFailed({"form": "You sign this step: approve it on the Sign-off tab."})
    reason = _clean(reason)
    if not reason:
        raise ValidationFailed({"reason": "Say how the signer approved (e.g. by email on 12 Oct)."})
    attachment = store_attachment(assessment, actor, filename, data)
    signer = row.signer
    now = _record_approval(assessment, row, actor, reason)
    row.evidence = attachment
    _event(assessment, "approved", row.role, actor, reason, for_user=signer, attachment=attachment)
    activity.record(
        "approved_on_behalf",
        actor,
        assessment,
        role=row.role,
        signer=signer.display_name if signer else None,
        reason=reason,
        attachment_name=attachment.filename,
        attachment_sha256=attachment.sha256,
    )
    role = row.role
    _advance(assessment, now)
    db.session.commit()
    return notifications.approved_on_behalf(assessment, role, signer, actor, reason)


def _record_approval(assessment, row: RaSignoff, user: User | None, comment) -> datetime:
    now = _now()
    row.approved_at = now
    row.signed_on = now.date()
    row.approved_by = user
    row.comment = comment
    _approve_building(assessment, row, user)
    return now


def _approve_building(assessment: RaAssessment, row: RaSignoff, user: User | None) -> None:
    """The building approver's signature (a step that signs while the building waits for
    approval) approves the new building too, if it is still waiting."""
    step = texts.step(assessment.formula_version, row.role)
    if step is None or step.condition != "building_pending" or assessment.location is None:
        return
    from .locations import approve_by_signoff

    approve_by_signoff(
        assessment.location,
        user,
        f"Approved by signing {assessment.ref_no or 'the RA'}: {step.label}.",
        assessment_id=assessment.id,
    )


def _advance(assessment: RaAssessment, now: datetime) -> None:
    """The first step in order with a signer that hasn't approved yet is up (an RA submitted
    before the building approver moved first still gets that signature); after the last one
    the assessment is approved."""
    following = [
        code
        for code in roles_of(assessment)
        if _signed(assessment, code) and signoff(assessment, code).approved_at is None
    ]
    if following:
        assessment.current_signoff_role = following[0]
    else:
        assessment.status = "approved"
        assessment.current_signoff_role = None
        assessment.approved_at = now
        # The approved RA keeps the building's profile as it is now (its PDF and Excel show it).
        from .locations import profile_snapshot

        assessment.profile_snapshot = profile_snapshot(assessment.location, now)


def return_to_draft(assessment, comment: str, user: User | None, permissions) -> None:
    if not can_return(assessment, user, permissions):
        raise NotAllowed
    role = assessment.current_signoff_role
    for row in assessment.signoffs:
        _clear_approval(row)
    assessment.status = "draft"
    assessment.current_signoff_role = None
    assessment.approved_at = None
    assessment.profile_snapshot = None
    assessment.returned_at = _now()
    assessment.returned_by = user
    assessment.returned_comment = comment
    # Need revision: the assessor accepts it first (reminded each working day until then).
    assessment.revision_accepted_at = assessment.revision_accepted_by = None
    assessment.revision_reminded_at = None
    follow_team(assessment)  # the LIC and LICOM steps sign as the Details tab says
    _event(assessment, "returned", role, user, comment)
    # Rejected (in approval) or Reopened (a final RA, no step waiting), as the history says it.
    decision = "reopened" if role is None else "rejected"
    activity.record(
        "assessment_returned", user, assessment, step=role, comment=comment, decision=decision
    )
    db.session.commit()
    notifications.revision_requested(
        assessment, assessor_of(assessment), user, comment, reopened=role is None
    )


def awaiting(assessment: RaAssessment) -> RaSignoff | None:
    if assessment.status != "in_signoff":
        return None
    return signoff(assessment, assessment.current_signoff_role)


def _clear_approval(row: RaSignoff) -> None:
    row.approved_at = row.signed_on = row.approved_by = row.comment = row.evidence = None
    # The reminder clock starts again when the assessment is (re)submitted.
    row.reminders_sent, row.last_reminded_at, row.escalated_at = 0, None, None


def _event(
    assessment, action: str, role: str | None, user: User | None, comment: str | None, **extra
):
    assessment.signoff_events.append(
        RaSignoffEvent(
            action=action, role=role, user=user, comment=comment, created_at=_now(), **extra
        )
    )
