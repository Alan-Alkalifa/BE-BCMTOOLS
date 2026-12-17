"""Who may sign an RA sign-off step, and the live default and fixed signers (picked on
Administration > RA configuration > Sign-off steps), like SCCA's.

A step's signer mode comes from the RA's configuration version (texts.Step):
- chosen: the assessor picks the signer on the Sign-off tab;
- default: the live default signer is filled in on a new RA and the assessor may change it;
- fixed: the live fixed signer signs; it is set at Submit and nobody on the RA can change it.
  If the fixed signer is away, BCM changes the signer of the waiting step;
- lic / licom: the LIC / LICOM picked on the Details tab (signoff.follow_team).
"""

from __future__ import annotations

from datetime import UTC, datetime

from ...extensions import db
from ...models import RaSignoff, RaStepSigner, User
from .access import signer_problem
from .texts import Step

FIXED_MISSING = (
    "{title} has no fixed signer who can sign. Ask BCM to set one in Administration > RA"
    " configuration > Sign-off steps."
)


def step_problem(step: Step | None, user: User | None, kind: str) -> str | None:
    """Why `user` can't sign `step` of a `kind` RA, or None."""
    problem = signer_problem(user, kind)
    if problem:
        return problem
    if step is not None and step.signer_roles:
        codes = {role.code for role in user.roles}
        if not codes & set(step.signer_roles):
            names = ", ".join(step.signer_roles)
            return f"{step.label} is signed by a user with the role {names}."
    return None


def live_signers(kind: str) -> dict[str, RaStepSigner]:
    rows = db.session.scalars(db.select(RaStepSigner).filter_by(kind=kind))
    return {row.step_code: row for row in rows}


def live_signer(kind: str, step_code: str) -> User | None:
    row = live_signers(kind).get(step_code)
    return row.user if row is not None else None


def set_live_signer(kind: str, step_code: str, user: User | None, actor: User | None):
    row = live_signers(kind).get(step_code)
    if row is None:
        row = RaStepSigner(kind=kind, step_code=step_code)
        db.session.add(row)
    row.user = user
    row.updated_by = actor
    row.updated_at = datetime.now(UTC).replace(tzinfo=None)
    return row


def comments_all_tabs(kind: str, step: Step | None) -> bool:
    """Whether the signer of this step comments on every tab: the live setting (RA
    configuration > Sign-off steps), else the step's flag in the RA's configuration version."""
    if step is None:
        return False
    row = live_signers(kind).get(step.code)
    if row is not None and row.comments_all_tabs is not None:
        return bool(row.comments_all_tabs)
    return step.comments_all_tabs


def set_comments_all_tabs(kind: str, step_code: str, value: bool, actor: User | None):
    row = live_signers(kind).get(step_code)
    if row is None:
        row = RaStepSigner(kind=kind, step_code=step_code)
        db.session.add(row)
    row.comments_all_tabs = value
    row.updated_by = actor
    row.updated_at = datetime.now(UTC).replace(tzinfo=None)
    return row


def fill(row: RaSignoff, user: User | None) -> None:
    """Put `user` on the step with their name, job title (the designation) and Sub Directorate
    from their profile, as SCCA keeps them when a signer is picked (for the reports)."""
    row.signer = user
    row.name = user.display_name if user else None
    row.designation = user.job_title if user else None
    row.sub_directorate = (user.sub_directorate or user.department) if user else None


def _row(assessment, code: str) -> RaSignoff:
    row = next((item for item in assessment.signoffs if item.role == code), None)
    if row is None:
        row = RaSignoff(role=code)
        assessment.signoffs.append(row)
    return row


def prefill(assessment, steps: list[Step], kind: str) -> None:
    """A new RA: fill the default and fixed steps with the live signers (when they may sign).
    A default step that already has a signer (copied from the last RA) keeps it."""
    live = live_signers(kind)
    for step in steps:
        if step.signer_mode not in ("default", "fixed"):
            continue
        setting = live.get(step.code)
        user = setting.user if setting is not None else None
        current = next((item for item in assessment.signoffs if item.role == step.code), None)
        if step.signer_mode == "default" and current is not None and current.signer is not None:
            continue
        if user is None or step_problem(step, user, kind) is not None:
            if step.signer_mode == "fixed" and current is not None:
                fill(current, None)
            continue
        row = _row(assessment, step.code)
        if row.signer is not user:
            fill(row, user)


def apply_fixed(assessment, steps: list[Step], kind: str) -> dict[str, str]:
    """At Submit: put the live fixed signer on each fixed step. Returns the errors of the
    fixed steps that have no fixed signer who may sign."""
    live = live_signers(kind)
    errors = {}
    for step in steps:
        if step.signer_mode != "fixed":
            continue
        setting = live.get(step.code)
        user = setting.user if setting is not None else None
        if user is None or step_problem(step, user, kind) is not None:
            if step.mandatory:
                errors[f"signoffs.{step.code}"] = FIXED_MISSING.format(title=step.label)
            else:
                current = next((r for r in assessment.signoffs if r.role == step.code), None)
                if current is not None:
                    fill(current, None)
            continue
        row = _row(assessment, step.code)
        if row.signer is not user:
            fill(row, user)
    return errors
