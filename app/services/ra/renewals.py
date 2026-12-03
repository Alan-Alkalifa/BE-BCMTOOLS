"""Monitoring > Renewals > Generate annual review (one row or the selected rows), as SCCA's
(services/scca/renewals.py).

For each last final RA: a new Annual review draft copying it (details, ratings, signers), dated
today. The user who generates becomes its assessor, and so its LIC. Its LICOM is the user they
pick (SCCA's contributor), of the access rules' contributor levels (D-2 by default) from any
directorate. Allowed with edit rights on the side for BCM (`ra.monitor` / `ra.manage`), the users
an access rule lets generate for the location, and the last final's assessor, LIC or LICOM. A
location with an open draft or approval is skipped.
"""

from __future__ import annotations

from ...errors import ValidationFailed
from ...extensions import db
from ...models import RaAssessment, User
from ...schemas.ra import AssessmentCreate
from ...schemas.ra.types import phone_problem
from ..scca.workdays import local_today
from . import access, activity, assessment_period, assessments, notifications, scope
from .formula import active_version
from .texts import team_name


def is_editor(assessment: RaAssessment, user: User | None) -> bool:
    """The last final's assessor, LIC or LICOM may renew it whatever their scope (as SCCA's
    assessor and contributor)."""
    return scope.is_editor(assessment, user)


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


def _check_licom(licom: User | None, actor: User | None, kind: str, rules) -> None:
    problem = scope.contributor_problem(licom, kind, scope.contributor_levels(rules))
    if problem is None and actor is not None and licom.id == actor.id:
        lic = team_name(kind, "lic")
        problem = f"Pick someone else. You are the assessor and {lic}."
    if problem:
        raise ValidationFailed({"licom_user_id": problem})


def _licom_phone(licom: User, source: RaAssessment) -> str | None:
    """Their profile's mobile, else the last final's LICOM mobile when it is the same person."""
    if licom.mobile_phone and not phone_problem(licom.mobile_phone):
        return licom.mobile_phone
    if source.licom_user_id == licom.id and source.licom_phone:
        return source.licom_phone
    return None


def generate(
    source_ids: list[int], actor: User | None, permissions, licom_user_id: int | None = None
) -> dict:
    rules = scope.active_rules()
    licom = db.session.get(User, licom_user_id) if licom_user_id else None
    sources = [db.session.get(RaAssessment, source_id) for source_id in source_ids]
    kinds = {source.location.kind for source in sources if source is not None}
    # An Annual review is started: 409 (nothing is generated) while the period is closed.
    for kind in sorted(kinds):
        assessment_period.ensure_open(kind, "annual_review")
    for kind in sorted(kinds):
        _check_licom(licom, actor, kind, rules)
    if not kinds:
        _check_licom(licom, actor, "head_office", rules)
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
        phone = _licom_phone(licom, source)
        if phone is None:
            licom_label = team_name(source.location.kind, "licom")
            refused.append(
                {
                    **ref,
                    "reason": f"{licom.name} has no mobile number in their user profile, so they"
                    f" can't be the {licom_label}. Ask an administrator to add it.",
                }
            )
            continue
        data = AssessmentCreate(
            location_id=source.location_id,
            period_year=today.year,
            assessment_date=today,
            reason="annual_review",
            # The copy brings the ratings and the signers along.
            copy_from_id=source.id,
            licom_user_id=licom.id,
            licom_phone=phone,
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
