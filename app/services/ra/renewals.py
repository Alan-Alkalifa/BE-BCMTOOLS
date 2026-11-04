"""Monitoring > Renewals > Generate annual review (one row or the selected rows), as SCCA's
(services/scca/renewals.py).

For each last final RA: a new Annual review draft copying it (details, team, ratings, signers),
dated today. The user who generates becomes its assessor, and so its LIC; the LICOM comes along.
Allowed with edit rights on the side for BCM (`ra.monitor` / `ra.manage`), the users an access
rule lets generate for the location, and the last final's assessor or LIC. A location with an
open draft or approval is skipped.
"""

from __future__ import annotations

from ...errors import ValidationFailed
from ...extensions import db
from ...models import RaAssessment, User
from ...schemas.ra import AssessmentCreate
from ..scca.workdays import local_today
from . import access, activity, assessments, notifications, scope
from .formula import active_version


def is_editor(assessment: RaAssessment, user: User | None) -> bool:
    """The last final's assessor or LIC may renew it whatever their scope (as SCCA's editors)."""
    return user is not None and user.id in {assessment.created_by_id, assessment.lic_user_id}


def can_generate(state: scope.LocationState, user: User | None, permissions, rules=None) -> bool:
    kind = state.location.kind
    return bool(
        user is not None
        and access.can(permissions, kind, "edit")
        and state.final is not None
        and state.open is None
        and state.location.is_active
        and (
            is_editor(state.final, user)
            or scope.allowed(user, permissions, state, "annual_review", generate=True, rules=rules)
        )
    )


def generate(source_ids: list[int], actor: User | None, permissions) -> dict:
    rules = scope.active_rules()
    today = local_today()
    created, skipped, refused = [], [], []
    for source_id in dict.fromkeys(source_ids):
        source = db.session.get(RaAssessment, source_id)
        if source is None or source.status != "approved":
            refused.append({"id": source_id, "reason": "Not a final RA."})
            continue
        ref = {"id": source.id, "ref_no": source.ref_no, "location": source.location.name}
        state = scope.location_states([source.location_id]).get(source.location_id)
        if state is None or state.final is None or state.final.id != source.id:
            refused.append({**ref, "reason": "A newer final RA exists."})
            continue
        if state.open is not None:
            skipped.append(
                {
                    **ref,
                    "open_id": state.open.id,
                    "open_ref_no": state.open.ref_no,
                    "reason": f"{state.open.ref_no or 'An RA'} is already open for"
                    f" {source.location.name}.",
                }
            )
            continue
        if not can_generate(state, actor, permissions, rules):
            refused.append(
                {**ref, "reason": "Outside your access scope (RA configuration > Access scope)."}
            )
            continue
        version = active_version(source.location.kind)
        if version is None:
            refused.append({**ref, "reason": "No active RA configuration version."})
            continue
        data = AssessmentCreate(
            location_id=source.location_id,
            period_year=today.year,
            assessment_date=today,
            reason="annual_review",
            # The copy brings the LICOM, the ratings and the signers along.
            copy_from_id=source.id,
        )
        try:
            draft = assessments.create(data, version, actor)
        except ValidationFailed as error:
            db.session.rollback()
            refused.append({**ref, "reason": _why(error.details)})
            continue
        activity.record("renewal_generated", actor, draft, renews=source.ref_no)
        notifications.annual_review_generated(draft, actor)
        db.session.commit()
        created.append(
            {
                "id": draft.id,
                "ref_no": draft.ref_no,
                "renews": source.ref_no,
                "location": draft.location.name,
            }
        )
    return {"created": created, "skipped": skipped, "refused": refused}


def _why(details: dict) -> str:
    """A refused copy in words."""
    if "lic_phone" in details:
        return (
            "You would be the LIC of the new RA, but your user profile has no mobile number."
            " Ask an administrator to add it."
        )
    messages = [str(message) for message in details.values() if message]
    return " ".join(messages) or "The last final RA can't be copied."
