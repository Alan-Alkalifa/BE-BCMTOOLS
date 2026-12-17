"""Request helpers and the response shapes shared by the RA route files."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal

from flask import abort, request
from werkzeug.exceptions import Forbidden

from ...auth import current_permissions, current_user
from ...errors import ValidationFailed
from ...extensions import db
from ...models import RaAssessment, RaAttachment, RaFormulaVersion, RaLocation, User
from ...models.ra import (
    CALL_TREE_FIELDS,
    KIND_INPUTS,
    KINDS,
    OCCUPANT_FIELDS,
    RATING_TEXT_FIELDS,
    RECOVERY_TEAM_FIELDS,
)
from ...services.ra import (
    access,
    assessments,
    comments,
    locations,
    monitoring,
    scope,
    signoff,
    windows,
)
from ...services.ra.calculator import HazardResult, Issue
from ...services.ra.formula import active_version, load_config
from ...services.ra.texts import role_short, role_title, team_name
from ...services.scca.workdays import local_today

LOCATION_FIELDS = (
    "id",
    "code",
    "kind",
    "name",
    "address",
    "province",
    "city",
    "district",
    "zip_code",
    "province_code",
    "regency_code",
    "district_code",
    "onsite_capacity",
    "evacuee_allowance",
    "hyspace_available",
    "hyspace_floor",
    "hyspace_capacity",
    "directorate",
    "sub_directorate",
    "org_group",
    "org_level",
    "division",
    "department",
    "region",
    "area",
    "region_description",
    "latitude",
    "longitude",
    "is_active",
)
HEADER_FIELDS = (
    "ref_no",
    "period_year",
    "assessment_date",
    "due_date",
    "reason",
    "lic_name",
    "lic_phone",
    "licom_name",
    "licom_phone",
)
CONTACT_FIELDS = ("kind", "seq", "name", "phone", "group_name", "floor", "address", "osm_ref")
SIGNOFF_FIELDS = (
    "role",
    "name",
    "designation",
    "sub_directorate",
    "signed_on",
    "approved_at",
    "comment",
)


def json_value(value):
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, datetime):
        return value.isoformat() + "Z"
    if isinstance(value, date):
        return value.isoformat()
    return value


def pick(obj, fields) -> dict:
    return {field: json_value(getattr(obj, field)) for field in fields}


def body(schema):
    """The JSON body validated against a Pydantic schema (invalid input becomes a 422)."""
    return schema.model_validate(request.get_json(silent=True) or {})


def display_name(user: User | None) -> str | None:
    return user.name if user else None


def user_ref(user: User | None) -> dict | None:
    if user is None:
        return None
    return {"id": user.id, "name": user.name, "email": user.email, "job_title": user.job_title}


def kind_arg() -> str:
    kind = request.args.get("kind") or "head_office"
    if kind not in KINDS:
        raise ValidationFailed({"kind": f"Use one of: {', '.join(KINDS)}."})
    return kind


def year_args() -> tuple[int | None, int | None]:
    """`?from=2016&to=2026`: review years, both included, either may be left out."""
    years = {}
    for name in ("from", "to"):
        text = request.args.get(name)
        if text in (None, ""):
            years[name] = None
            continue
        if not text.isdigit() or not 1900 <= int(text) <= 2100:
            raise ValidationFailed({name: "Use a year, e.g. 2016."})
        years[name] = int(text)
    if years["from"] and years["to"] and years["from"] > years["to"]:
        raise ValidationFailed({"to": "Cannot be before the from year."})
    return years["from"], years["to"]


def require_kind(kind: str, level: str = "access") -> str:
    """403 unless the user holds RA (head office) or RA Branch `level` for `kind`."""
    if not access.allows(current_permissions(), kind, level):
        raise Forbidden(access.NO_ACCESS[kind])
    return kind


def visible_kind(level: str = "access") -> str | None:
    """None when the user holds `level` on both sides (RA and RA Branch), else the one kind
    they hold it on."""
    allowed = access.kinds(current_permissions(), level)
    if not allowed:
        raise Forbidden(access.NO_ACCESS["head_office"])
    return None if len(allowed) == len(KINDS) else allowed[0]


def kind_scope(level: str = "access") -> str | None:
    """For lists that may hold both kinds: `kind=all` gives the sides the user may see
    (visible_kind); any other kind (none: head office) must be one of theirs."""
    if request.args.get("kind") != "all":
        return require_kind(kind_arg(), level)
    return visible_kind(level)


def require_version(kind: str) -> RaFormulaVersion:
    version = active_version(kind)
    if version is None:
        abort(503)
    return version


def not_yours(assessment: RaAssessment) -> str:
    licom = team_name(assessment.formula_version.kind, "licom")
    return (
        f"This RA opens for its assessor, its {licom}, its signers and BCM. "
        "Ask one of them, or BCM, if you need it."
    )


def not_editor(assessment: RaAssessment) -> str:
    licom = team_name(assessment.formula_version.kind, "licom")
    return f"Only the assessor and the {licom} of this RA can change it."


def get_assessment(assessment_id: int, level: str | tuple[str, ...] = "access") -> RaAssessment:
    """The assessment, if the user holds `level` (or one of the levels) on its side and may open
    it (scope.can_view, as SCCA's)."""
    assessment = db.get_or_404(RaAssessment, assessment_id)
    _require_any(assessment.formula_version.kind, level)
    if not scope.can_view(assessment, current_user(), current_permissions()):
        raise Forbidden(not_yours(assessment))
    return assessment


def get_editable(assessment_id: int) -> RaAssessment:
    """The assessment, if the user has edit rights on its side and is its assessor or LICOM."""
    assessment = get_assessment(assessment_id, "edit")
    if not scope.is_editor(assessment, current_user()):
        raise Forbidden(not_editor(assessment))
    return assessment


def get_location(location_id: int, level: str | tuple[str, ...] = "access") -> RaLocation:
    """The building or branch, if the user holds `level` (or one of the levels) on its side.
    A deleted one is gone (404)."""
    location = db.get_or_404(RaLocation, location_id)
    if location.deleted_at is not None:
        abort(404)
    _require_any(location.kind, level)
    return location


def _require_any(kind: str, level: str | tuple[str, ...]) -> None:
    levels = (level,) if isinstance(level, str) else level
    if not any(access.allows(current_permissions(), kind, one) for one in levels):
        raise Forbidden(access.NO_ACCESS[kind])


def can_delete(record, module) -> bool:
    return module.can_delete(record, current_user(), current_permissions())


def workflow(assessment: RaAssessment) -> dict:
    """Status, who is up next, what the current user may do, and the sign-off history."""
    user, permissions = current_user(), current_permissions()
    awaiting = signoff.awaiting(assessment)
    # Past its assessment window and grace: read-only until a new window or an exception. A
    # rejected draft can be changed straight away, as SCCA's.
    editable = (
        assessment.status == "draft"
        and access.can(permissions, assessment.formula_version.kind, "edit")
        and scope.is_editor(assessment, user)
        and not windows.is_closed(assessment)
    )
    accepted_by = assessment.revision_accepted_by
    return {
        "status": assessment.status,
        "current_signoff_role": assessment.current_signoff_role,
        "awaiting_signer": user_ref(awaiting.signer) if awaiting else None,
        # The waiting step as the reassign dialog needs it: LIC or LICOM step and its number.
        "awaiting_step_team": signoff.team_step(assessment, assessment.current_signoff_role),
        "can_edit": editable,
        "can_submit": editable,
        # The window or exception the RA was started under: its last day to change and submit,
        # its phase (open, grace, closed) and why it is read-only when closed.
        "window": windows.state(assessment),
        # False while the building stops the RA being submitted (inactive, rejected, or new and
        # waiting for approval without a step for that in the RA's version); why in
        # `location_problem`.
        "location_approved": signoff.location_problem(assessment) is None,
        "location_problem": signoff.location_problem(assessment),
        # The steps that sign this RA, in order: the version's building_pending steps only while
        # its building is new and waiting for approval (kept from Submit once submitted).
        "signoff_step_codes": list(signoff.roles_of(assessment)),
        "building_pending": signoff.building_pending(assessment),
        "can_approve": signoff.can_approve(assessment, user, permissions),
        "can_return": signoff.can_return(assessment, user, permissions),
        # BCM (ra.manage): change the signer of the waiting step or approve it on their behalf.
        "can_act_for_signer": signoff.can_act_for_signer(assessment, user, permissions),
        "submitted_at": json_value(assessment.submitted_at),
        "submitted_by": display_name(assessment.submitted_by),
        "approved_at": json_value(assessment.approved_at),
        "returned_at": json_value(assessment.returned_at),
        "returned_by": display_name(assessment.returned_by),
        "returned_comment": assessment.returned_comment,
        # need_revision (rejected, no change saved since), in_revision (changed since), or None.
        # revision_accepted_at / _by: the first change saved after the rejection.
        "revision_state": signoff.revision_state(assessment),
        "revision_accepted_at": json_value(assessment.revision_accepted_at),
        "revision_accepted_by": display_name(accepted_by) if accepted_by else None,
        "can_accept_revision": signoff.can_accept_revision(assessment, user),
        "signoff_history": [signoff_event(event) for event in assessment.signoff_events],
        # Review comments, as SCCA's: the tabs the user may comment on now, and every comment
        # (kept after a rejection, so the assessor reads them while revising).
        "permissions": {
            "comment_tabs": list(comments.comment_tabs(assessment, user, permissions)),
        },
        # assessor or licom: they read the review comments but don't add them.
        "my_role": scope.my_role(assessment, user),
        "comments": [comment_view(comment) for comment in assessment.comments],
    }


def comment_view(comment) -> dict:
    return {
        "id": comment.id,
        "tab": comment.tab,
        "body": comment.body,
        "author": display_name(comment.author),
        "author_role": comment.author_role,
        "created_at": json_value(comment.created_at),
    }


def attachment_ref(row) -> dict | None:
    if row is None:
        return None
    return {
        "id": row.id,
        "filename": row.filename,
        "size": row.size,
        "url": f"/api/ra/assessments/{row.assessment_id}/attachments/{row.id}",
    }


def signoff_event(event) -> dict:
    """One line of the sign-off history. An approval on the signer's behalf has `for_user`
    (the signer) and the evidence; a signer change (`reassigned`) `for_user` (the old signer)
    and `to_user` (the new one)."""
    return {
        "action": event.action,
        "role": event.role,
        "user": display_name(event.user),
        "comment": event.comment,
        "at": json_value(event.created_at),
        "on_behalf": event.on_behalf,
        "for_user": display_name(event.for_user),
        "to_user": display_name(event.to_user),
        "attachment": attachment_ref(event.attachment),
    }


def signoff_row(row) -> dict:
    return {
        **pick(row, SIGNOFF_FIELDS),
        "signer": user_ref(row.signer),
        "approved_by": display_name(row.approved_by),
        "evidence": attachment_ref(row.evidence),
    }


def issues(items: list[Issue]) -> list[dict]:
    return [{"field": item.field, "message": item.message} for item in items]


def result(value: HazardResult) -> dict:
    return {
        "gross_probability": value.gross_probability,
        "gross_impact": value.gross_impact,
        "gross_level": value.gross_level,
        "residual_probability": value.residual_probability,
        "residual_impact": value.residual_impact,
        "residual_level": value.residual_level,
        "is_rated": value.is_rated,
    }


def heat_map(cells: dict, matrix: dict) -> list[dict]:
    """All 25 cells, probability 5 to 1 and impact 1 to 5, with the hazards in each."""
    return [
        {
            "probability": probability,
            "impact": impact,
            "level": matrix[(probability, impact)],
            "hazards": cells.get((probability, impact), []),
        }
        for probability in range(5, 0, -1)
        for impact in range(1, 6)
    ]


def summary(assessment: RaAssessment) -> dict:
    return {
        "id": assessment.id,
        **pick(assessment, ("ref_no", "period_year", "assessment_date", "due_date", "reason")),
        "location": pick(assessment.location, ("id", "code", "kind", "name", "region")),
        "rated_count": assessment.rated_count,
        "hazard_count": len(assessment.formula_version.hazards),
        "highest_gross_level": assessment.highest_gross_level,
        "highest_residual_level": assessment.highest_residual_level,
        "is_complete": assessment.calculated_at is not None,
        "status": assessment.status,
        "current_signoff_role": assessment.current_signoff_role,
        "current_step_title": role_title(
            assessment.formula_version, assessment.current_signoff_role
        ),
        "current_step_short": role_short(
            assessment.formula_version, assessment.current_signoff_role
        ),
        "is_returned": assessment.status == "draft" and assessment.returned_at is not None,
        "revision_state": signoff.revision_state(assessment),
        "approved_at": json_value(assessment.approved_at),
        # When an approved RA must be renewed (its due date, or a year after it was assessed).
        "renewal_date": json_value(monitoring.renewal_date(assessment))
        if assessment.status == "approved"
        else None,
        "created_by": display_name(assessment.created_by),
        "updated_at": json_value(assessment.updated_at),
        # The current user may open it (scope.can_view): a link, else plain text.
        "can_open": scope.can_view(assessment, current_user(), current_permissions()),
        "renewal_of": renewal_ref(assessment.renewal_of),
        "migrated": assessment.migrated_at is not None,
    }


def migrated(assessment: RaAssessment) -> dict | None:
    """How a migrated RA came in (Administration > RA migration), else null."""
    if assessment.migrated_at is None:
        return None
    source = db.session.scalars(
        db.select(RaAttachment).where(
            RaAttachment.assessment_id == assessment.id,
            RaAttachment.purpose == "migration_source",
        )
    ).first()
    return {
        "at": json_value(assessment.migrated_at),
        "approved_outside_on": json_value(assessment.approved_outside_on),
        "workbook": attachment_ref(source),
    }


def renewal_ref(assessment: RaAssessment | None) -> dict | None:
    if assessment is None:
        return None
    return {
        "id": assessment.id,
        "ref_no": assessment.ref_no,
        "status": assessment.status,
        "can_open": scope.can_view(assessment, current_user(), current_permissions()),
    }


def manage_row(assessment: RaAssessment) -> dict:
    """A Manage row, as SCCA's: the summary with the user's role and what to do next."""
    return {
        **summary(assessment),
        "my_role": scope.my_role(assessment, current_user(), directorate=True),
        "next_step": next_step(assessment),
    }


def next_step(assessment: RaAssessment) -> str | None:
    """What the assessor should do next, in a few words (Manage, as SCCA's)."""
    if assessment.status == "in_signoff":
        waiting = monitoring.waiting_step(assessment)
        title = role_title(assessment.formula_version, waiting.role)
        who = f" ({waiting.signer.name})" if waiting.signer else ""
        days = waiting.working_days_waiting
        plural = "" if days == 1 else "s"
        return f"Waiting for {title}{who}, {days} working day{plural}"
    if assessment.status == "approved":
        renewed = db.session.scalar(
            db.select(RaAssessment.id).where(RaAssessment.renewal_of_id == assessment.id).limit(1)
        )
        if renewed is not None:
            return "Renewal started"
        due = monitoring.renewal_date(assessment)
        if due is None:
            return None
        days = (due - local_today()).days
        if days < 0:
            return f"Renewal overdue by {-days} days"
        if days <= monitoring.RENEWAL_WINDOW_DAYS:
            return f"Renewal due in {days} days"
        return None
    state = signoff.revision_state(assessment)
    if state is not None:
        # As SCCA's: the step that rejected it.
        rejected = max(
            (event for event in assessment.signoff_events if event.action == "returned"),
            key=lambda event: (event.created_at, event.id),
            default=None,
        )
        where = (
            f" at {role_title(assessment.formula_version, rejected.role)}"
            if rejected is not None and rejected.role
            else ""
        )
        if state == "need_revision":
            return f"Rejected{where}: fix and resubmit"
        return f"Rejected{where}: revision in progress"
    if signoff.location_problem(assessment):
        noun = "branch" if assessment.formula_version.kind == "branch" else "building"
        return f"The {noun} isn't ready for sign-off"
    if signoff.licom_problem(assessment):
        return f"Pick another {team_name(assessment.formula_version.kind, 'licom')}"
    hazards = len(assessment.formula_version.hazards)
    if assessment.calculated_at is None or assessment.rated_count < hazards:
        return f"Rate all {hazards} hazards"
    missing = [
        step.code
        for step in signoff.steps_of(assessment)
        if step.mandatory and step.signer_mode != "fixed" and not _has_signer(assessment, step.code)
    ]
    if missing:
        return "Assign sign-off users"
    return "Ready to submit"


def _has_signer(assessment: RaAssessment, code: str) -> bool:
    return any(row.role == code and row.signer_id for row in assessment.signoffs)


def version_move(assessment: RaAssessment) -> dict:
    """A draft on an older configuration version can move to the active one of its kind
    (POST .../move-version), as SCCA's."""
    latest = active_version(assessment.formula_version.kind)
    return {
        "latest_version": latest.code if latest is not None else None,
        "can_move_version": bool(
            assessment.status == "draft"
            and latest is not None
            and latest.id != assessment.formula_version_id
            and access.can(current_permissions(), assessment.formula_version.kind, "edit")
            and scope.is_editor(assessment, current_user())
        ),
    }


def detail(assessment: RaAssessment) -> dict:
    evaluation = assessments.evaluate(assessment)
    totals = evaluation.summary
    version = assessment.formula_version
    matrix = load_config(version).matrix
    inputs = KIND_INPUTS[version.kind]
    rows = sorted(assessment.ratings, key=lambda row: row.hazard.no)
    return {
        "id": assessment.id,
        "kind": version.kind,
        "formula_version": version.code,
        **version_move(assessment),
        "can_delete": can_delete(assessment, assessments),
        **pick(assessment, HEADER_FIELDS),
        "lic_user": user_ref(assessment.lic_user),
        "licom_user": user_ref(assessment.licom_user),
        # Only the assessor picks the LICOM; why the picked one can't stay, if so.
        "is_assessor": signoff.is_assessor(assessment, current_user()),
        "licom_problem": signoff.licom_problem(assessment),
        # A draft's date outside this year up to today: shown on the field, stops submitting.
        "assessment_date_problem": (
            signoff.assessment_date_problem(assessment.assessment_date)
            if assessment.status == "draft"
            else None
        ),
        "renewal_of": renewal_ref(assessment.renewal_of),
        "location": pick(assessment.location, LOCATION_FIELDS),
        "ratings": [
            {
                "code": row.hazard.code,
                **{name: assessments.to_api(getattr(row, name)) for name in inputs},
                **{name: getattr(row, name) for name in RATING_TEXT_FIELDS},
                "review_from_year": row.review_from_year,
                "review_to_year": row.review_to_year,
                "result": result(evaluation.results[row.hazard.code]),
                "issues": issues(evaluation.issues[row.hazard.code]),
                "warnings": issues(evaluation.warnings[row.hazard.code]),
            }
            for row in rows
        ],
        "summary": {
            "total": totals.total,
            "rated": totals.rated,
            "complete": totals.complete,
            "counts": totals.counts,
            "highest_gross_level": totals.highest_gross_level,
            "highest_residual_level": totals.highest_residual_level,
            "heat_maps": {
                kind: heat_map(cells, matrix) for kind, cells in totals.heat_maps.items()
            },
        },
        "signoffs": [signoff_row(row) for row in assessment.signoffs],
        "migrated": migrated(assessment),
        **workflow(assessment),
        "is_complete": assessment.calculated_at is not None,
        "calculated_at": json_value(assessment.calculated_at),
        "created_by": display_name(assessment.created_by),
        "updated_by": display_name(assessment.updated_by),
        "created_at": json_value(assessment.created_at),
        "updated_at": json_value(assessment.updated_at),
    }


def location_approval(location: RaLocation) -> dict:
    """Where the building's four-eyes approval stands."""
    return {
        "status": location.approval_status,
        "action": location.approval_action,
        "requested_by": display_name(location.requested_by),
        "requested_at": json_value(location.requested_at),
        "decided_by": display_name(location.decided_by),
        "decided_at": json_value(location.decided_at),
        "note": location.decision_note,
    }


def location_summary(location: RaLocation) -> dict:
    latest = location.assessments[0] if location.assessments else None
    # Its last final RA: New assessment offers Annual review only for a building that has one.
    final = next((row for row in location.assessments if row.status == "approved"), None)
    return {
        **pick(location, LOCATION_FIELDS),
        "in_service": location.in_service,
        # A new RA can be made for it (active and not rejected).
        "assessable": location.assessable,
        # The people working on site: the occupants' employees (None without occupants).
        "onsite_employees": (
            sum(row.employee_count or 0 for row in location.occupants)
            if location.occupants
            else None
        ),
        "approval": location_approval(location),
        "approval_can": locations.approval_actions(location, current_user(), current_permissions()),
        "assessment_count": len(location.assessments),
        "latest_assessment": summary(latest) if latest else None,
        "final_assessment": summary(final) if final else None,
        "updated_at": json_value(location.updated_at),
    }


def location_detail(location: RaLocation) -> dict:
    # A unit's critical rating is its division's in the module's active version.
    live = active_version(location.kind)
    rated = {row.ref: row.critical_rating for row in live.divisions} if live else {}
    return {
        **location_summary(location),
        "can_delete": can_delete(location, locations),
        "assessments": [summary(row) for row in location.assessments],
        "contacts": [pick(row, CONTACT_FIELDS) for row in location.contacts],
        "occupants": [
            {
                **pick(row, ("seq", *OCCUPANT_FIELDS)),
                "critical_rating": rated.get(row.division_id) if row.division_id else None,
            }
            for row in location.occupants
        ],
        "occupant_summary": locations.occupant_summary(location),
        "recovery_team": [
            pick(row, ("seq", *RECOVERY_TEAM_FIELDS)) for row in location.recovery_team
        ],
        "call_tree": [pick(row, ("seq", *CALL_TREE_FIELDS)) for row in location.call_tree],
        "created_by": display_name(location.created_by),
        "updated_by": display_name(location.updated_by),
    }


# --- Column sorting (as SCCA's tables) ---------------------------------------------------------


def _sort_value(value):
    if value is None or value == "":
        return (1, 0, "")
    if isinstance(value, bool):
        return (0, 0, int(value))
    if isinstance(value, (int, float)):
        return (0, 0, value)
    return (0, 1, str(value).lower())


def sort_requested(keys: dict) -> bool:
    """`?sort=<column>` names a column of `keys`."""
    return request.args.get("sort") in keys


def sorted_rows(rows: list[dict], keys: dict) -> list[dict]:
    """Serialised rows sorted by `?sort=<column>&dir=asc|desc`, as SCCA's tables. An unknown
    column keeps the service order; empty values come last, whichever way the column runs."""
    getter = keys.get(request.args.get("sort") or "")
    if getter is None:
        return rows
    descending = request.args.get("dir") == "desc"
    filled = [row for row in rows if _sort_value(getter(row))[0] == 0]
    empty = [row for row in rows if _sort_value(getter(row))[0] == 1]
    filled.sort(key=lambda row: _sort_value(getter(row)), reverse=descending)
    return filled + empty


def at(*path: str):
    """A sort getter for a value inside a serialised row (`at("location", "name")`)."""

    def get(row):
        value = row
        for name in path:
            value = value.get(name) if isinstance(value, dict) else None
        return value

    return get


def ranked(order: tuple, *path: str):
    """A sort getter that orders a word by its place in `order` (Low < Medium < High)."""
    get = at(*path)
    return lambda row: order.index(get(row)) if get(row) in order else None


def page_rows(rows: list[dict], default: int) -> dict:
    """One page of already serialised rows."""
    page = max(request.args.get("page", 1, type=int), 1)
    per_page = min(max(request.args.get("per_page", default, type=int), 1), 100)
    start = (page - 1) * per_page
    return {
        "items": rows[start : start + per_page],
        "page": page,
        "per_page": per_page,
        "total": len(rows),
        "pages": (len(rows) + per_page - 1) // per_page,
    }
