from dataclasses import dataclass
from datetime import UTC, date, datetime

from werkzeug.exceptions import Conflict, Forbidden

from ...errors import ValidationFailed
from ...extensions import db
from ...models import (
    RaAssessment,
    RaFormulaVersion,
    RaLocation,
    RaRating,
    RaSignoff,
    User,
)
from ...models.ra import (
    CUSTOM_DUE_REASON,
    FIRST_REASON,
    KIND_INPUTS,
    NOT_APPLICABLE,
    RATING_INPUTS,
    RATING_TEXT_FIELDS,
    REF_PREFIXES,
    RENEWAL_REASON,
)
from ...schemas.ra import AssessmentCreate, AssessmentUpdate, NewBuildingAssessmentCreate, RatingIn
from ...schemas.ra.types import phone_problem
from ..common import add_months, blank, next_ref_no, reject_duplicates
from ..scca.workdays import local_today
from . import activity, approvals, locations, signers, signoff, texts, windows
from .access import is_manager, signer_problem
from .calculator import (
    HazardResult,
    Issue,
    Summary,
    hazard_issues,
    hazard_warnings,
    rate_hazard,
    summarise,
)
from .formula import load_config

HEADER_FIELDS = {"period_year", "assessment_date", "due_date", "lic_phone", "licom_phone", "reason"}
# The location incident team: LIC and LICOM (for branches the BOSM and the NRSOH), each a BCM
# Tools user (name copied from the directory) with a mobile number.
TEAM_MEMBERS = ("lic", "licom")


def _lic_assessor_problem(assessment: RaAssessment) -> str:
    lic = texts.team_name(assessment.formula_version.kind, "lic")
    return f"The {lic} is the assessor: the person who makes the RA."


@dataclass(frozen=True)
class Evaluation:
    results: dict[str, HazardResult]
    issues: dict[str, list[Issue]]
    warnings: dict[str, list[Issue]]
    summary: Summary


def to_stored(value):
    return NOT_APPLICABLE if value == "N/A" else value


def to_api(value):
    return "N/A" if value == NOT_APPLICABLE else value


def list_assessments(page: int, per_page: int, **filters):
    """One page of `assessments_query(**filters)`, the newest change first."""
    return db.paginate(
        assessments_query(**filters),
        page=page,
        per_page=per_page,
        max_per_page=100,
        error_out=False,
    )


def assessments_query(
    kind: str,
    q: str | None,
    location_id: int | None,
    year: int | None,
    level: str | None,
    status: str | None = None,
    awaiting_user: User | None = None,
    reason: str | None = None,
    viewer: User | None = None,
    permissions=(),
    mine: bool = False,
    state: str | None = None,
):
    """Only the RAs `viewer` may open (scope.visible_to, as SCCA's). `status` need_revision /
    in_revision, or `state` (Manage's Status filter: a draft never rejected, need_revision,
    in_revision), narrow the drafts; `status` draft keeps every draft, as before.
    `awaiting_user`: only assessments whose current sign-off step is theirs. `mine` (Manage):
    the RAs the viewer is the assessor or LICOM of, and the generated annual reviews their
    access scope opens."""
    from . import scope

    query = db.select(RaAssessment).join(RaAssessment.location).where(RaLocation.kind == kind)
    query = scope.visible_to(query, viewer, permissions, kind)
    if mine:
        query = scope.mine(query, viewer, kind)
    returned = (RaAssessment.status == "draft") & RaAssessment.returned_at.is_not(None)
    for value in (status, state):
        if value == "need_revision":
            query = query.where(returned, RaAssessment.revision_accepted_at.is_(None))
        elif value == "in_revision":
            query = query.where(returned, RaAssessment.revision_accepted_at.is_not(None))
        elif value == "draft" and value is state:
            # A draft that was never rejected (a rejected one is Need revision or In revision).
            query = query.where(RaAssessment.status == "draft", RaAssessment.returned_at.is_(None))
        elif value:
            query = query.where(RaAssessment.status == value)
    if awaiting_user is not None:
        query = query.join(
            RaSignoff,
            (RaSignoff.assessment_id == RaAssessment.id)
            & (RaSignoff.role == RaAssessment.current_signoff_role),
        ).where(RaAssessment.status == "in_signoff", RaSignoff.signer_id == awaiting_user.id)
    if q:
        term = f"%{q}%"
        query = query.where(
            RaLocation.name.ilike(term)
            | RaLocation.code.ilike(term)
            | RaAssessment.ref_no.ilike(term)
        )
    if location_id:
        query = query.where(RaAssessment.location_id == location_id)
    if year:
        query = query.where(RaAssessment.period_year == year)
    if level:
        query = query.where(RaAssessment.highest_residual_level == level)
    if reason:
        query = query.where(RaAssessment.reason == reason)
    return query.order_by(RaAssessment.updated_at.desc(), RaAssessment.id.desc())


def create(
    data: AssessmentCreate,
    version: RaFormulaVersion,
    user: User | None,
    commit: bool = True,
    check_window: bool = True,
) -> RaAssessment:
    """`version` is the active formula of the location's kind. `commit=False`: only flushed.
    `check_window=False`: seeded demo RAs, which are history."""
    location = db.session.get(RaLocation, data.location_id)
    if location is None or location.deleted_at is not None or location.kind != version.kind:
        raise ValidationFailed({"location_id": "Choose an active location."})
    if not location.assessable:
        noun = "branch" if location.kind == "branch" else "building"
        state = "rejected" if location.approval_status == "rejected" else "inactive"
        raise ValidationFailed(
            {"location_id": f"This {noun} is {state}, so no assessment can be made for it."}
        )

    # A "Windows only" reason waits for its assessment window (or an exception). Checked
    # before anything is built, for every way an RA is started.
    reason = _starting_reason(data, location)
    start = windows.check_start(version.kind, reason, location) if check_window else None
    with db.session.no_autoflush:
        assessment = _build(data, version, location, user)
        windows.stamp(assessment, start)
    db.session.add(assessment)
    activity.record(
        "assessment_created",
        user,
        assessment,
        reason=assessment.reason,
        copied_from=data.copy_from_id,
    )
    if commit:
        db.session.commit()
    else:
        db.session.flush()
    return assessment


def create_with_building(
    data: NewBuildingAssessmentCreate, version: RaFormulaVersion, user: User | None
) -> RaAssessment:
    """RA › New with the reason New building: the building (waiting for approval), its profile
    and the RA are saved together, or nothing is. Errors on the building's own fields are keyed
    `location.<field>`; the profile's `contacts.N.<field>`, `occupants.N.<field>`, …"""
    windows.check_start(version.kind, FIRST_REASON, name=data.location.name)
    try:
        assessment = _create_with_building(data, version, user)
    except Exception:
        db.session.rollback()
        raise
    db.session.commit()
    approvals.building_requested(assessment.location)
    return assessment


def _create_with_building(data, version, user):
    try:
        location = locations.create(data.location, user, commit=False)
    except ValidationFailed as error:
        raise ValidationFailed(
            {f"location.{key}": message for key, message in error.details.items()}
        ) from None
    locations.set_contacts(location, data.contacts, user, commit=False)
    locations.set_occupants(location, data.occupants, user, commit=False)
    locations.set_recovery_team(location, data.recovery_team, user, commit=False)
    locations.set_call_tree(location, data.call_tree, user, commit=False)
    fields = data.model_dump(
        exclude_unset=True,
        exclude={"location", "contacts", "occupants", "recovery_team", "call_tree"},
    )
    header = AssessmentCreate.model_validate(
        {**fields, "location_id": location.id, "reason": "new_building"}
    )
    return create(header, version, user, commit=False)


def _starting_reason(data: AssessmentCreate, location: RaLocation) -> str:
    """The reason a new RA will have: the one sent, else Annual review for a building with a final
    RA and New building for one without (as _check_reason)."""
    if data.reason:
        return data.reason
    has_final = any(row.status == "approved" for row in location.assessments)
    return RENEWAL_REASON if has_final else FIRST_REASON


def _build(data: AssessmentCreate, version, location: RaLocation, user: User | None):
    # The location is attached last: attaching it adds the assessment to the session, and a
    # validation error must not leave a half-built assessment behind.
    assessment = RaAssessment(
        formula_version=version, status="draft", created_by=user, updated_by=user
    )
    source = _copy_source(data.copy_from_id, location)
    if source is not None:
        for member in TEAM_MEMBERS:
            for part in ("user", "name", "phone"):
                setattr(assessment, f"{member}_{part}", getattr(source, f"{member}_{part}"))
    _apply_header(assessment, data, data.model_fields_set - {"location_id", "copy_from_id"})
    _lic_is_assessor(assessment, data, data.model_fields_set, user)
    _apply_team(assessment, data, data.model_fields_set - {"lic_user_id"})
    _check_team(assessment)
    _check_period(assessment, location.id)
    _check_reason(assessment, location, "reason" in data.model_fields_set)
    _link_renewal(assessment, location, source)
    _apply_due_date(assessment)
    prefix = f"{REF_PREFIXES[version.kind]}-{assessment.period_year}-"
    assessment.ref_no = next_ref_no(RaAssessment.ref_no, prefix)
    if source is not None:
        # An annual review rates every hazard anew, from nothing. A structural change starts
        # from the earlier cycle's ratings.
        if assessment.reason != "annual_review":
            _copy_children(assessment, source)
        signoff.copy_signers(assessment, source)
    signoff.prefill(assessment)
    if data.signoffs is not None:
        signoff.assign(assessment, data.signoffs)
    signoff.follow_team(assessment)
    recompute(assessment)
    assessment.location = location
    return assessment


def _signers(assessment: RaAssessment) -> dict[str, int | None]:
    return {row.role: row.signer_id for row in assessment.signoffs}


def update(assessment: RaAssessment, data: AssessmentUpdate, user: User | None) -> RaAssessment:
    signoff.ensure_draft(assessment)
    fields = data.model_fields_set
    # Changing a draft's reason starts an RA of that reason: its window (or an exception).
    restarted = "reason" in fields and data.reason != assessment.reason
    start = (
        windows.check_start(assessment.formula_version.kind, data.reason, assessment.location)
        if restarted
        else None
    )
    plain = {field for field in fields if field != "signoffs" and hasattr(assessment, field)}
    before = {field: getattr(assessment, field) for field in plain}
    signers_before = _signers(assessment)
    if "lic_user_id" in fields and data.lic_user_id != assessment.created_by_id:
        raise ValidationFailed({"lic_user_id": _lic_assessor_problem(assessment)})
    # The assessor picks the LICOM; the LICOM can still edit their own mobile number.
    if (
        "licom_user_id" in fields
        and data.licom_user_id != assessment.licom_user_id
        and (user is None or user.id != assessment.created_by_id)
    ):
        licom = texts.team_name(assessment.formula_version.kind, "licom")
        raise Forbidden(f"Only the assessor can change the {licom}.")
    with db.session.no_autoflush:
        _apply_header(assessment, data, fields - {"signoffs"})
        _apply_team(assessment, data, fields)
        if fields & {"period_year", "reason"}:
            _check_period(assessment, assessment.location_id)
        if "reason" in fields:
            _check_reason(assessment, assessment.location, True)
            _link_renewal(assessment, assessment.location)
        if fields & {"assessment_date", "due_date", "reason"}:
            _apply_due_date(assessment)
        if data.signoffs is not None:
            signoff.assign(assessment, data.signoffs, user)
        signoff.follow_team(assessment)
        if restarted:
            windows.stamp(assessment, start)
    edited = activity.changed(before, {field: getattr(assessment, field) for field in plain})
    after = _signers(assessment)
    steps = sorted(role for role in after if after[role] != signers_before.get(role))
    if edited or steps:
        activity.record(
            "assessment_updated", user, assessment, fields=edited or None, signers=steps or None
        )
    if edited:
        signoff.mark_changed(assessment, user)  # a signer change alone is not a revision
    return _save(assessment, user)


def set_ratings(assessment: RaAssessment, items: list[RatingIn], user: User | None):
    signoff.ensure_draft(assessment)
    reject_duplicates("ratings", [item.code for item in items])
    version = assessment.formula_version
    hazards = {hazard.code: hazard for hazard in version.hazards}
    check_ratings(items, set(hazards), version.kind)

    existing = {row.hazard.code: row for row in assessment.ratings}
    touched = []
    for item in items:
        row = existing.get(item.code)
        if row is None:
            row = RaRating(hazard=hazards[item.code])
            assessment.ratings.append(row)
        for field in item.model_fields_set - {"code"}:
            value = getattr(item, field)
            stored = to_stored(value) if field in RATING_INPUTS else value
            if getattr(row, field) != stored:
                touched.append(item.code)
            setattr(row, field, stored)
    recompute(assessment)
    if touched:
        hazards_changed = sorted(set(touched))
        activity.record("ratings_saved", user, assessment, hazards=hazards_changed)
        signoff.mark_changed(assessment, user)
    return _save(assessment, user)


def check_ratings(items: list[RatingIn], codes: set[str], kind: str) -> None:
    """Unknown hazards, and inputs the workbook of this kind does not have (branches have no
    gross impacts and no separate after-mitigation probability)."""
    errors = {}
    unused = set(RATING_INPUTS) - set(KIND_INPUTS[kind])
    this_year = local_today().year
    for item in items:
        if item.code not in codes:
            errors[f"ratings.{item.code}"] = "Unknown hazard."
        start, end = item.review_from_year, item.review_to_year
        if start is not None and end is not None and start > end:
            errors[f"ratings.{item.code}.review_to_year"] = "Cannot be before the from year."
        if end is not None and end > this_year:
            errors[f"ratings.{item.code}.review_to_year"] = f"Cannot be after {this_year}."
        for name in sorted(unused & item.model_fields_set):
            if getattr(item, name) is not None:
                errors[f"ratings.{item.code}.{name}"] = "Not rated in a branch assessment."
    if errors:
        raise ValidationFailed(errors)


def evaluate(assessment: RaAssessment) -> Evaluation:
    """Results, issues and warnings per rated hazard, and the assessment summary."""
    config = load_config(assessment.formula_version)
    results, issues, warnings = {}, {}, {}
    for row in assessment.ratings:
        code = row.hazard.code
        inputs = {name: getattr(row, name) for name in KIND_INPUTS[config.kind]}
        texts = {name: getattr(row, name) for name in RATING_TEXT_FIELDS}
        results[code] = rate_hazard(inputs, config.matrix, config.kind)
        issues[code] = hazard_issues(inputs, texts, results[code], config.kind)
        warnings[code] = hazard_warnings(results[code])
    return Evaluation(results, issues, warnings, summarise(config, results, issues))


def recompute(assessment: RaAssessment) -> Evaluation:
    evaluation = evaluate(assessment)
    for row in assessment.ratings:
        result = evaluation.results[row.hazard.code]
        row.gross_probability = result.gross_probability
        row.gross_impact = result.gross_impact
        row.gross_level = result.gross_level
        row.residual_impact = result.residual_impact
        row.residual_level = result.residual_level
    summary = evaluation.summary
    assessment.rated_count = summary.rated
    assessment.highest_gross_level = summary.highest_gross_level
    assessment.highest_residual_level = summary.highest_residual_level
    assessment.calculated_at = datetime.now(UTC).replace(tzinfo=None) if summary.complete else None
    return evaluation


def can_delete(assessment: RaAssessment, user: User | None, permissions) -> bool:
    """The creator while it is a draft, or a BCM admin of its side (ra.manage or
    ra_branch.manage) at any time."""
    if user is None:
        return False
    if is_manager(permissions, assessment.formula_version.kind):
        return True
    return assessment.status == "draft" and assessment.created_by_id == user.id


def delete(assessment: RaAssessment, user: User | None = None) -> None:
    # Logged before the RA goes: the log keeps its reference and building.
    activity.record("assessment_deleted", user, assessment, status=assessment.status)
    db.session.delete(assessment)
    db.session.commit()


def _save(assessment: RaAssessment, user: User | None) -> RaAssessment:
    assessment.updated_by = user
    db.session.commit()
    return assessment


def _apply_header(assessment: RaAssessment, data, fields: set[str]) -> None:
    for field in fields & HEADER_FIELDS:
        setattr(assessment, field, getattr(data, field))


def _apply_team(assessment: RaAssessment, data, fields: set[str]) -> None:
    """Pick the LIC or LICOM: their name comes from the user directory, and their mobile number
    too unless one is sent or already filled in."""
    errors = {}
    for member in TEAM_MEMBERS:
        field = f"{member}_user_id"
        if field not in fields:
            continue
        user = db.session.get(User, getattr(data, field))
        problem = signer_problem(user, assessment.formula_version.kind)
        if (
            problem is None
            and member == "licom"
            and user is not None
            and user.id in signoff.assessor_ids(assessment)
        ):
            problem = signoff.licom_assessor_problem(assessment.formula_version.kind)
        if problem:
            errors[field] = problem
            continue
        setattr(assessment, f"{member}_user", user)
        setattr(assessment, f"{member}_name", user.display_name or user.email)
        phone = f"{member}_phone"
        if phone not in fields and blank(getattr(assessment, phone)) and user.mobile_phone:
            setattr(assessment, phone, user.mobile_phone)
    if errors:
        raise ValidationFailed(errors)


def _lic_is_assessor(assessment: RaAssessment, data, fields: set[str], user: User | None) -> None:
    """The person who makes the RA is always its LIC, looked up from the user directory: name,
    and their mobile number unless one is sent (or copied from their own earlier RA)."""
    if "lic_user_id" in fields and (user is None or data.lic_user_id != user.id):
        raise ValidationFailed({"lic_user_id": _lic_assessor_problem(assessment)})
    if user is None:
        return
    problem = signer_problem(user, assessment.formula_version.kind)
    if problem:
        raise ValidationFailed({"lic_user_id": problem})
    kept = assessment.lic_user is user and not blank(assessment.lic_phone)
    assessment.lic_user = user
    assessment.lic_name = user.display_name or user.email
    if "lic_phone" not in fields and not kept:
        # Their profile's mobile only when it is a phone number ("-" is not): otherwise the
        # LIC mobile is asked for.
        mobile = user.mobile_phone
        assessment.lic_phone = mobile if mobile and not phone_problem(mobile) else None


def _check_team(assessment: RaAssessment) -> None:
    missing = {}
    for member in TEAM_MEMBERS:
        if getattr(assessment, f"{member}_user") is None:
            missing[f"{member}_user_id"] = "Choose a BCM Tools user."
        if blank(getattr(assessment, f"{member}_phone")):
            missing[f"{member}_phone"] = "Required."
    if missing:
        raise ValidationFailed(missing)


def _check_reason(assessment: RaAssessment, location: RaLocation, sent: bool) -> None:
    """Annual review renews the building's last final RA; New building is its first RA. Not
    sent on a new RA: whichever of the two fits."""
    others = [row for row in location.assessments if row is not assessment and row.id is not None]
    has_final = any(row.status == "approved" for row in others)
    if not sent:
        if assessment.reason is None:
            assessment.reason = RENEWAL_REASON if has_final else FIRST_REASON
        return
    if assessment.reason == RENEWAL_REASON and not has_final:
        raise ValidationFailed(
            {"reason": "Annual review renews the last final RA; this building has none yet."}
        )
    if assessment.reason == FIRST_REASON and others:
        raise ValidationFailed(
            {"reason": "This building already has an RA: choose another reason."}
        )


def _link_renewal(
    assessment: RaAssessment, location: RaLocation, source: RaAssessment | None = None
) -> None:
    """An Annual review renews the final RA it copies, else the building's last final RA (the
    Manage list's Renews). Any other reason renews nothing."""
    if assessment.reason != RENEWAL_REASON:
        assessment.renewal_of = None
        return
    if source is not None and source.status == "approved":
        assessment.renewal_of = source
        return
    finals = [
        row
        for row in location.assessments
        if row is not assessment and row.id is not None and row.status == "approved"
    ]
    assessment.renewal_of = max(finals, key=lambda row: (row.period_year, row.id), default=None)


def assessment_date_problem(assessment_date: date | None, today: date | None = None) -> str | None:
    """The assessment date is from 1 January of this year (WIB) to today, for every reason
    (signoff.assessment_date_problem). Not checked for seeded, copied or renewed RAs."""
    return signoff.assessment_date_problem(assessment_date, today)


def _check_period(assessment: RaAssessment, location_id: int) -> None:
    """One RA per building per period. A Structural change may follow in the same period, once
    every RA of the building for that period is final."""
    query = db.select(RaAssessment).where(
        RaAssessment.location_id == location_id,
        RaAssessment.period_year == assessment.period_year,
    )
    if assessment.id is not None:
        query = query.where(RaAssessment.id != assessment.id)
    same = list(db.session.scalars(query))
    if not same:
        return
    year = assessment.period_year
    if assessment.reason == CUSTOM_DUE_REASON:
        open_ = next((row for row in same if row.status != "approved"), None)
        if open_ is None:
            return
        message = (
            f"The RA for {year} ({open_.ref_no}) isn't final yet. "
            "A structural change can start once it is final."
        )
    else:
        message = f"This location already has an assessment for {year}."
    raise ValidationFailed({"period_year": message})


def _apply_due_date(assessment: RaAssessment) -> None:
    """The renewal date follows the assessment's configuration version, except for a Structural
    change (SCCA's System change), whose date is chosen within that renewal period."""
    start: date | None = assessment.assessment_date
    if start is None:
        raise ValidationFailed({"assessment_date": "Required."})
    months = assessment.formula_version.renewal_months or 12
    standard = add_months(start, months)
    if assessment.reason != CUSTOM_DUE_REASON:
        assessment.due_date = standard
        return
    if assessment.due_date is None:
        raise ValidationFailed(
            {
                "due_date": (
                    "Required for a structural change. It can be sooner than "
                    f"{_renewal_period(months)}."
                )
            }
        )
    if assessment.due_date < start:
        raise ValidationFailed({"due_date": "Cannot be before the assessment date."})
    if assessment.due_date > standard:
        raise ValidationFailed(
            {
                "due_date": (
                    f"Cannot be later than {_renewal_period(months)} after the assessment date."
                )
            }
        )


def _renewal_period(months: int) -> str:
    if months % 12 == 0:
        years = months // 12
        if years == 1:
            return "one year"
        return f"{years} years"
    return f"{months} month" + ("s" if months != 1 else "")


def _copy_source(source_id: int | None, location: RaLocation) -> RaAssessment | None:
    if source_id is None:
        return None
    source = db.session.get(RaAssessment, source_id)
    if source is None or source.location_id != location.id:
        raise ValidationFailed({"copy_from_id": "Choose an earlier assessment of this location."})
    return source


REVIEW_YEARS = ("review_from_year", "review_to_year")


def _copy_children(assessment: RaAssessment, source: RaAssessment) -> None:
    """Ratings (with their review years), matched by hazard code in case the formula version
    changed. Not for an annual review, which starts unrated. Contacts,
    occupants, the recovery team and the call tree belong to the location, so all cycles
    already share them."""
    hazards = {hazard.code: hazard for hazard in assessment.formula_version.hazards}
    for row in source.ratings:
        hazard = hazards.get(row.hazard.code)
        if hazard is None:
            continue
        inputs = KIND_INPUTS[assessment.formula_version.kind]
        names = (*inputs, *RATING_TEXT_FIELDS, *REVIEW_YEARS)
        values = {name: getattr(row, name) for name in names}
        assessment.ratings.append(RaRating(hazard=hazard, **values))


def move_version(
    assessment: RaAssessment, version: RaFormulaVersion, user: User | None
) -> list[str]:
    """Move a draft to `version` (the active one of its kind), as SCCA's: its hazards, rating
    guides, risk matrix, statements and sign-off steps become that version's. A hazard rated on
    the old version keeps its ratings when the new version still has its code; ratings of a
    hazard the new version no longer has are cleared. Sign-off steps the new version no longer
    has are dropped, and a signer who may no longer sign a step is cleared. Returns what was
    cleared, for the editor to redo."""
    if assessment.status != "draft":
        raise Conflict("Only a draft can move to another configuration version.")
    signoff.ensure_draft(assessment)
    if version.kind != assessment.formula_version.kind:
        raise Conflict("That version is for the other kind of RA.")
    if assessment.formula_version_id == version.id:
        raise Conflict(f"This RA already uses {version.code}.")
    old_code = assessment.formula_version.code
    signoff.mark_changed(assessment, user)
    hazards = {hazard.code: hazard for hazard in version.hazards}
    cleared: list[str] = []
    for row in list(assessment.ratings):
        target = hazards.get(row.hazard.code)
        if target is None:
            cleared.append(f"Ratings of {row.hazard.code} ({row.hazard.short_name})")
            assessment.ratings.remove(row)
        else:
            row.hazard = target

    assessment.formula_version = version
    steps = {step.code: step for step in texts.steps(version)}
    for row in list(assessment.signoffs):
        step = steps.get(row.role)
        if step is None:
            if row.signer is not None:
                cleared.append(f"Sign-off {row.role.replace('_', ' ')}")
            assessment.signoffs.remove(row)
        elif row.signer is not None and step.signer_mode in ("chosen", "default"):
            if signers.step_problem(step, row.signer, version.kind) is not None:
                cleared.append(f"Sign-off {step.title}")
                row.signer = None
                row.name = row.designation = None
    signoff.prefill(assessment)
    signoff.follow_team(assessment)
    recompute(assessment)
    activity.record(
        "version_moved",
        user,
        assessment,
        from_version=old_code,
        to_version=version.code,
        cleared=cleared or None,
    )
    _save(assessment, user)
    return cleared
