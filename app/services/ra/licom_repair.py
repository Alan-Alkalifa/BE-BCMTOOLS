"""Repair RAs whose LICOM step and Details tab name different people (BCM's review, Dec 2026).

The LICOM sign-off step signs as the assessment's LICOM. Before that rule, BCM's reassign
during approval changed only the step, so a returned RA could show one LICOM on Details and
another on the step. `flask ra repair-licom [--dry-run]` lists every RA that isn't final and
differs, and fixes the safe ones: the step follows Details on a draft (also Need revision or In
revision) and on an RA in approval whose LICOM step isn't signed yet. A LICOM who is the
assessor, or a LICOM step already signed, is left for BCM to fix by hand. Audited per RA.
"""

from __future__ import annotations

from dataclasses import dataclass

from ...extensions import db
from ...models import RaAssessment
from . import activity, monitoring, signoff

FIXED = "fixed"
LEFT_ASSESSOR = "left: the LICOM is the assessor"
LEFT_SIGNED = "left: the LICOM step is already signed"


@dataclass
class Finding:
    assessment: RaAssessment
    status: str
    details_licom: str | None
    step_signer: str | None
    action: str  # FIXED, LEFT_ASSESSOR or LEFT_SIGNED


def _name(user) -> str | None:
    return (user.display_name or user.email) if user is not None else None


def find() -> list[Finding]:
    """Every RA that isn't final whose LICOM differs between Details and its step, or whose LICOM
    is the assessor, with what repairing does about it."""
    found: list[Finding] = []
    query = db.select(RaAssessment).where(RaAssessment.status.in_(("draft", "in_signoff")))
    for assessment in db.session.scalars(query.order_by(RaAssessment.id)):
        licom = assessment.licom_user
        if licom is None:
            continue
        step = next((s for s in signoff.steps_of(assessment) if signoff.is_licom_step(s)), None)
        if step is None:
            continue
        row = signoff.signoff(assessment, step.code)
        signer = row.signer if row is not None else None
        is_assessor = licom.id in signoff.assessor_ids(assessment)
        differs = signer is None or signer.id != licom.id
        if not (differs or is_assessor):
            continue
        if is_assessor:
            action = LEFT_ASSESSOR
        elif row is not None and row.approved_at is not None:
            action = LEFT_SIGNED
        else:
            action = FIXED
        found.append(
            Finding(
                assessment,
                monitoring.status_label(assessment) or assessment.status,
                _name(licom),
                _name(signer),
                action,
            )
        )
    return found


def repair(dry_run: bool = False) -> list[Finding]:
    """List and, unless `dry_run`, fix what is safe: the step follows Details. One audit event
    per RA fixed (`ra.licom_repaired`, naming the old and new signer)."""
    findings = find()
    if dry_run:
        return findings
    for finding in findings:
        if finding.action != FIXED:
            continue
        signoff.follow_team(finding.assessment)
        activity.record(
            "licom_repaired",
            None,
            finding.assessment,
            step_signer_was=finding.step_signer,
            licom=finding.details_licom,
            status=finding.status,
        )
    db.session.commit()
    return findings


def line(finding: Finding) -> str:
    a = finding.assessment
    return (
        f"{a.ref_no or f'#{a.id}'} | {finding.status} | Details: {finding.details_licom or '-'} | "
        f"step: {finding.step_signer or '-'} | {finding.action}"
    )


__all__ = ["FIXED", "LEFT_ASSESSOR", "LEFT_SIGNED", "Finding", "find", "line", "repair"]
