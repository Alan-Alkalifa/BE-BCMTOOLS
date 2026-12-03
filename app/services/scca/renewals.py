"""Monitoring > Renewals > Generate annual review (one row or the selected rows).

For each last final SCCA: the user who generates becomes the new draft's assessor, with the
contributor they picked if any (a user of the access rules' contributor levels, D-2 by default,
from any directorate). The contributor is optional here; it can be set in the draft.
Allowed for BCM (`scca.approval.manage`), the users an access rule lets generate for the
application's directorate, and the last final's assessor and contributor. An application with
an open draft or approval is skipped.
"""

from __future__ import annotations

from ...extensions import db
from ...models import SccaAssessment, SccaFormulaVersion, User
from . import access, assessments, notifications, scope


def generate(
    source_ids: list[int],
    contributor_id: int | None,
    actor: User | None,
    permissions,
    version: SccaFormulaVersion,
    *,
    check_window: bool = True,
) -> dict:
    """Generate annual review drafts. `check_window=False`: the demo seed only."""
    from ...errors import ValidationFailed

    # The contributor is optional: the drafts can be given one later, in Manage.
    contributor = db.session.get(User, contributor_id) if contributor_id else None
    problem = None
    if contributor_id and contributor is None:
        problem = "Unknown user."
    elif contributor is not None:
        problem = scope.contributor_problem(contributor)
        if problem is None and actor is not None and contributor.id == actor.id:
            problem = "Pick someone else: you are the assessor."
    if problem:
        raise ValidationFailed({"contributor_id": problem})
    rules = scope.active_rules()
    annual = scope.annual_reason()
    created, skipped, refused = [], [], []
    for source_id in dict.fromkeys(source_ids):
        source = db.session.get(SccaAssessment, source_id)
        if source is None or source.status != "final" or source.application_id is None:
            refused.append({"id": source_id, "reason": "Not a final SCCA."})
            continue
        state = scope.app_states([source.application_id]).get(source.application_id)
        if state is None or state.final_id != source.id:
            refused.append(
                {"id": source.id, "ref_no": source.ref_no, "reason": "A newer final SCCA exists."}
            )
            continue
        if not (
            scope.allowed(actor, permissions, state, annual, generate=True, rules=rules)
            or access.is_editor(source, actor)
        ):
            refused.append(
                {
                    "id": source.id,
                    "ref_no": source.ref_no,
                    "reason": "Outside your access scope (SCCA configuration > Access scope).",
                }
            )
            continue
        try:
            draft = assessments.renew(
                source,
                version,
                actor,
                contributor=contributor,
                generated=True,
                check_window=check_window,
            )
        except ValidationFailed as error:
            # The last final's header no longer passes (e.g. a list value retired since).
            db.session.rollback()
            refused.append(
                {
                    "id": source.id,
                    "ref_no": source.ref_no,
                    "reason": "; ".join(f"{k}: {v}" for k, v in error.details.items())
                    or "The last final SCCA can't be copied.",
                }
            )
            continue
        except assessments.RenewalExists as error:
            skipped.append(
                {
                    "id": source.id,
                    "ref_no": source.ref_no,
                    "open_id": error.open_id,
                    "open_ref_no": error.open_ref_no,
                    "reason": error.description,
                }
            )
            continue
        notifications.annual_review_generated(draft, actor)
        db.session.commit()
        created.append(
            {
                "id": draft.id,
                "ref_no": draft.ref_no,
                "renews": source.ref_no,
                "application_name": draft.application_name,
            }
        )
    return {"created": created, "skipped": skipped, "refused": refused}
