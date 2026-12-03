from collections import Counter
from datetime import UTC, date, datetime, timedelta

from sqlalchemy import and_, func, or_
from sqlalchemy.orm import aliased
from werkzeug.exceptions import Conflict, Forbidden

from ...errors import ValidationFailed
from ...extensions import db
from ...models import (
    Application,
    SccaAnswer,
    SccaAssessment,
    SccaFormulaVersion,
    SccaInterdependency,
    SccaRecoveryValue,
    SccaSignoff,
    User,
)
from ...models.scca import CATEGORIES
from ...schemas.scca.assessment import (
    AnswerIn,
    AssessmentCreate,
    AssessmentUpdate,
    InterdependencyIn,
    SignoffIn,
)
from ..admin import applications
from . import access, activity, dr, signers, windows
from . import config as scca_config
from .calculator import FormulaConfig, calculate, validate_ratings
from .formula import load_config
from .recovery import interdependency_gaps, validate_interdependencies, validate_recovery_values
from .workdays import local_today

NO_ACCESS = "This user has no SCCA access. Ask an administrator to give them a role."
OWN_SIGNOFF = (
    "The assessor or contributor can't sign their own SCCA. Pick someone else for this step."
)
# Application-tab fields whose choices come from a configuration list.
CHOICE_FIELDS = {
    "assessment_reason": "assessment_reason",
    "deployment_model": "deployment_model",
    "business_days": "business_days",
    "business_hours": "business_hours",
}
# Start renewal opens this many days before the renewal date.
RENEWAL_WINDOW_DAYS = 90
CHILD_FIELDS = {"answers", "interdependencies", "recovery_values", "signoffs"}
LOCKED_FIELDS = {"assessor", "ref_no", "contributor_id", "application_id"}
# Saving any of these (the Application tab) links the SCCA to its application again.
APPLICATION_LINK_FIELDS = {
    "application_id",
    "application_code",
    "application_name",
    "assessment_reason",
}
DUE_DATE_FIELDS = {"assessment_date", "assessment_reason", "due_date"}
OVERRIDE_FIELDS = {"override_type", "override_category", "justification", "cim_ref_no"}
RESULT_FIELDS = (
    "confidentiality_score",
    "confidentiality_weight_set",
    "integrity_score",
    "availability_score",
    "cia_score",
    "cia_level",
    "poloss_score",
    "poloss_weight_set",
    "poloss_level",
)
RECOVERY_COPY_FIELDS = (
    "availability_sla",
    "mtd",
    "rto",
    "rpo",
    "ha",
    "dr_capacity",
    "instance_type",
    "dr_type",
)
CATEGORY_RANK = {category: rank for rank, category in enumerate(reversed(CATEGORIES))}


_RENEWED = aliased(SccaAssessment)
LIST_SORT = {
    "ref_no": SccaAssessment.ref_no,
    "application_name": SccaAssessment.application_name,
    "application_code": SccaAssessment.application_code,
    "assessor": SccaAssessment.assessor,
    "computed_category": SccaAssessment.computed_category,
    "assessment_reason": SccaAssessment.assessment_reason,
    "final_category": SccaAssessment.final_category,
    "status": SccaAssessment.status,
    "pending_role": SccaAssessment.pending_role,
    "assessment_date": SccaAssessment.assessment_date,
    "due_date": SccaAssessment.due_date,
    "updated_at": SccaAssessment.updated_at,
    "renews": (
        db.select(_RENEWED.ref_no)
        .where(_RENEWED.id == SccaAssessment.renewal_of_id)
        .scalar_subquery()
    ),
}


def list_assessments(
    q: str | None,
    category: str | None,
    page: int,
    per_page: int,
    user: User | None = None,
    roles: list[str] | None = None,
    status: str | None = None,
    waiting_for_me: bool = False,
    mine: bool = False,
    needs_action: bool = False,
    reason: str | None = None,
    sort: str | None = None,
    direction: str = "desc",
    max_per_page: int = 100,
):
    """One page of the SCCAs this user may open. The Manage export asks for every row
    (`max_per_page`); the list pages are capped at 100."""
    query = access.visible_to(db.select(SccaAssessment), user, roles or [])
    if reason:
        query = query.where(SccaAssessment.assessment_reason == reason)
    if waiting_for_me:
        query = access.waiting_for(query, user)
    if mine:
        # Manage: the SCCAs I assess or contribute to.
        if user is None:
            query = query.where(db.false())
        else:
            from . import scope

            drafts = scope.viewable_draft_ids(user, roles or [])
            query = query.where(
                or_(
                    SccaAssessment.created_by_id == user.id,
                    SccaAssessment.contributor_id == user.id,
                    SccaAssessment.id.in_(drafts or {0}),
                )
            )
    if needs_action:
        renewal = aliased(SccaAssessment)
        renewed = db.select(renewal.id).where(renewal.renewal_of_id == SccaAssessment.id).exists()
        soon = local_today() + timedelta(days=RENEWAL_WINDOW_DAYS)
        query = query.where(
            or_(
                SccaAssessment.status == "draft",
                and_(
                    SccaAssessment.status == "final",
                    SccaAssessment.due_date <= soon,
                    ~renewed,
                ),
            )
        )
    if status:
        query = query.where(SccaAssessment.status == status)
    if q:
        term = f"%{q}%"
        query = query.where(
            SccaAssessment.application_name.ilike(term)
            | SccaAssessment.application_code.ilike(term)
            | SccaAssessment.ref_no.ilike(term)
        )
    if category:
        query = query.where(SccaAssessment.final_category == category)
    column = LIST_SORT.get(sort or "")
    if column is not None:
        ordered = column.desc() if direction == "desc" else column.asc()
        # Empty values last, whichever way the column runs.
        query = query.order_by(column.is_(None), ordered, SccaAssessment.id.desc())
    else:
        query = query.order_by(SccaAssessment.updated_at.desc(), SccaAssessment.id.desc())
    return db.paginate(
        query, page=page, per_page=per_page, max_per_page=max_per_page, error_out=False
    )


APPLICATION_FIELDS = (
    "application_code",
    "application_name",
    "application_description",
    "application_owner",
    "it_support",
    "business_stakeholders",
    "country",
    "vendor_name",
    "deployment_model",
    "customer_facing",
    "business_days",
    "business_hours",
)


def search_applications(q: str | None, limit: int = 20, ids: set[int] | None = None):
    """Active applications of the master matching `q` (within `ids` when given), each with its
    latest SCCA (whose application tab prefills a new SCCA). Only the header is shared, so the
    search covers every SCCA, not just the ones the user can open."""
    query = applications.search(q, active=True)
    if ids is not None:
        query = query.where(Application.id.in_(ids or {0}))
    rows = db.session.scalars(query.limit(limit)).all()
    return [(row, applications.latest_assessment(row)) for row in rows]


def assessment_date_problem(value: date | None, today: date | None = None) -> str | None:
    """The date a person picks: it can be back-dated within this year (WIB), not into an
    earlier year and not into the future. Checked on create and when the date changes; renewals
    and generated annual reviews take today, and a draft kept from an earlier year still saves."""
    if value is None:
        return None
    today = today or local_today()
    if value > today:
        return "The assessment date can't be in the future."
    if value.year < today.year:
        return f"The assessment date can be earlier this year, but not before 1 Jan {today.year}."
    return None


def _check_assessment_date(assessment: SccaAssessment) -> None:
    if problem := assessment_date_problem(assessment.assessment_date):
        raise ValidationFailed({"assessment_date": problem})


def create(
    data: AssessmentCreate,
    version: SccaFormulaVersion,
    user: User | None,
    permissions: list[str] | None = None,
    *,
    check_date: bool = True,
    require_final_links: bool = True,
    migrate_to: Application | None = None,
    commit: bool = True,
    check_window: bool = True,
) -> SccaAssessment:
    """`check_date=False` for seeded SCCAs, whose dates go back years on purpose;
    `require_final_links=False` for seeded links to applications seeded without a final SCCA.
    `migrate_to` (Administration > SCCA migration): the SCCA of a signed workbook goes
    straight to this application, without the reason, access scope and required-header rules
    (the workbook is a record of what was signed, as it was), nor the assessment windows.
    `check_window=False`: seeded demo SCCAs, which are history."""
    assessment = SccaAssessment(formula_version=version, created_by=user, updated_by=user)
    config = load_config(version)
    cfg = scca_config.for_version(version)

    _apply_fields(assessment, data, cfg)
    if check_date:
        _check_assessment_date(assessment)
    _assign_creator(assessment, user)
    if data.contributor_id is not None:
        set_contributor(assessment, data.contributor_id, user)
    apply_people(assessment)
    if migrate_to is not None:
        assessment.application = migrate_to
        assessment.application_code = migrate_to.application_code
        chosen_due = assessment.due_date
        _apply_due_date(assessment, required=False, cfg=cfg, lenient=True)
        assessment.due_date = chosen_due or assessment.due_date
    else:
        if assessment.assessment_reason:
            applications.link(assessment, data.application_id, cfg, user)
            _check_and_link_previous(assessment, cfg, user, permissions, own_id=None)
        _apply_due_date(assessment, required=True, cfg=cfg)
        if check_window:
            windows.stamp(assessment, windows.check_start(cfg, assessment))
    assessment.ref_no = _next_ref_no(assessment.assessment_date or local_today())
    _upsert_answers(assessment, data.answers, config)
    validate_interdependencies(data.interdependencies, cfg)
    sources = _link_interdependencies(
        assessment, data.interdependencies, cfg, require_final=require_final_links
    )
    _replace_interdependencies(assessment, data.interdependencies, cfg, sources)
    signers.prefill(assessment, cfg)
    _recompute(assessment, config)
    _validate_override(assessment)

    db.session.add(assessment)
    db.session.flush()
    activity.log(
        "created",
        assessment,
        user,
        reason=assessment.assessment_reason,
        category_to=assessment.final_category,
        **_window_detail(assessment),
    )
    if commit:
        db.session.commit()
    return assessment


def update(
    assessment: SccaAssessment, data: AssessmentUpdate, user: User | None, roles: list[str]
) -> SccaAssessment:
    before, category = activity.snapshot(assessment), assessment.final_category
    if "contributor_id" in data.model_fields_set and data.contributor_id != (
        assessment.contributor_id
    ):
        if not access.permissions(assessment, user, roles).can_set_contributor:
            raise ValidationFailed(
                {"contributor_id": "Only the assessor can change the contributor."}
            )
        set_contributor(assessment, data.contributor_id, user)
    cfg = scca_config.for_assessment(assessment)
    picked = (assessment.application_id, assessment.assessment_reason)
    date_before = assessment.assessment_date
    _apply_fields(assessment, data, cfg)
    sent = data.model_fields_set
    if "assessment_date" in sent and assessment.assessment_date != date_before:
        _check_assessment_date(assessment)
    apply_people(assessment)
    # The Application tab sends the whole header (with the name), so it is checked as a whole.
    # Other tabs send only their own fields (the Recovery tab sends customer_facing), and must
    # not fail on a header field that belongs to the Application tab.
    if APPLICATION_LINK_FIELDS & sent and assessment.assessment_reason:
        applications.link(assessment, data.application_id, cfg, user)
        linked = assessment.application.id if assessment.application else None
        if (linked, assessment.assessment_reason) != picked:
            _check_and_link_previous(assessment, cfg, user, roles, own_id=assessment.id)
            # A new reason or application is checked like a new start (assessment windows).
            windows.stamp(assessment, windows.check_start(cfg, assessment))
    if "application_name" in sent:
        _apply_due_date(assessment, required=True, cfg=cfg)
    elif DUE_DATE_FIELDS & sent:
        _apply_due_date(assessment, required=False, cfg=cfg)
    _recompute(assessment, load_config(assessment.formula_version))
    if OVERRIDE_FIELDS & sent:
        _validate_override(assessment)
    activity.log_changes("updated", assessment, user, before, category)
    return _save(assessment, user)


def set_answers(
    assessment: SccaAssessment, answers: list[AnswerIn], user: User | None
) -> SccaAssessment:
    before, category = activity.snapshot(assessment), assessment.final_category
    config = load_config(assessment.formula_version)
    _upsert_answers(assessment, answers, config)
    _recompute(assessment, config)
    activity.log_changes("ratings_saved", assessment, user, before, category)
    return _save(assessment, user)


def set_interdependencies(
    assessment: SccaAssessment,
    items: list[InterdependencyIn],
    user: User | None,
    *,
    require_final: bool = True,
) -> SccaAssessment:
    """`require_final=False` (SCCA migration): a signed workbook's link to an application that
    has no final SCCA keeps the workbook's values."""
    before, category = activity.snapshot(assessment), assessment.final_category
    cfg = scca_config.for_assessment(assessment)
    validate_interdependencies(items, cfg, assessment.interdependencies)
    sources = _link_interdependencies(assessment, items, cfg, require_final=require_final)
    _replace_interdependencies(assessment, items, cfg, sources)
    activity.log_changes("interdependencies_saved", assessment, user, before, category)
    return _save(assessment, user)


INTERDEPENDENCY_FROM_FINAL = ("criticality_category", "rto", "rpo", "dr_capacity")
INTERDEPENDENCY_REQUIRED = {
    "criticality_category": "category",
    "rto": "RTO (hours)",
    "rpo": "RPO",
    "dr_capacity": "DR capacity (%)",
    "processing_mode": "processing mode",
    "dependency": "dependency",
}


def _link_interdependencies(
    assessment: SccaAssessment,
    items: list[InterdependencyIn],
    cfg=None,
    *,
    require_final: bool = True,
) -> list[int | None]:
    """Each upstream/downstream application comes from the application master: an active one
    (or one this SCCA already lists), not the SCCA's own, once per direction. Every field but
    the workaround and the gap notes is required. The row keeps the application's name.

    The category, RTO, RPO and DR capacity are the application's current final SCCA's (read-only
    in the form; what a client sends is replaced) and stored on the row with that SCCA's id, so
    the row keeps them when the application is reassessed. Only an application with a final SCCA
    can be added; one this SCCA already lists without one (added before this rule) keeps what the
    assessor entered. Returns the source SCCA id per item."""
    from ...models import Application

    stored = {row.application_id for row in assessment.interdependencies if row.application_id}
    seen: set[tuple[str, int]] = set()
    errors: dict[str, str] = {}
    sources: list[int | None] = [None] * len(items)
    for index, item in enumerate(items):
        prefix = f"interdependencies.{index}"
        application = (
            db.session.get(Application, item.application_id) if item.application_id else None
        )
        if application is None and item.application_id is None and item.system_name:
            # Older clients send only the name: link it when it is a code or name in the list.
            application = (
                applications.by_code(item.system_name)
                or db.session.scalars(
                    db.select(Application).where(
                        func.lower(Application.application_name) == item.system_name.strip().lower()
                    )
                ).first()
            )
        if application is None:
            errors[f"{prefix}.application_id"] = "Pick the application from the application list."
            continue
        if assessment.application_id and application.id == assessment.application_id:
            errors[f"{prefix}.application_id"] = "This is the SCCA's own application."
        elif not application.is_active and application.id not in stored:
            errors[f"{prefix}.application_id"] = (
                f"{application.application_code} is inactive. Pick another application."
            )
        elif (item.direction, application.id) in seen:
            errors[f"{prefix}.application_id"] = (
                f"{application.application_code} is already a {item.direction} application."
            )
        seen.add((item.direction, application.id))
        item.application_id = application.id
        item.system_name = application.application_name
        values = applications.characteristics(application, cfg)
        if (
            values["final"] is None
            and require_final
            and application.id not in stored
            and f"{prefix}.application_id" not in errors
        ):
            errors[f"{prefix}.application_id"] = (
                f"{application.application_code} has no final SCCA yet. Only an application "
                "with a final SCCA can be added."
            )
            continue
        if values["final"] is not None:
            sources[index] = values["final"]["id"]
            for field in INTERDEPENDENCY_FROM_FINAL:
                if values[field] not in (None, ""):
                    setattr(item, field, values[field])
        for field, label in INTERDEPENDENCY_REQUIRED.items():
            value = getattr(item, field)
            if value is None or (isinstance(value, str) and not value.strip()):
                errors[f"{prefix}.{field}"] = f"Enter the {label}."
    if errors:
        raise ValidationFailed(errors)
    return sources


def _check_and_link_previous(
    assessment: SccaAssessment, cfg, user: User | None, permissions, own_id: int | None
) -> None:
    """The reason and access scope rules for the picked application (services/scca/scope.py),
    and an Annual review's link to the final SCCA it renews."""
    from . import scope

    if permissions is None:
        from ..admin import rbac

        permissions = rbac.permission_codes(user) if user else []
    db.session.flush()
    scope.check_pick(assessment, cfg, user, permissions, own_id)
    if scope.reason_kind(cfg, assessment.assessment_reason) == "annual":
        if assessment.application is not None:
            assessment.renewal_of = applications.latest_final(assessment.application)
    elif assessment.renewal_of_id is not None and assessment.status == "draft":
        assessment.renewal_of = None


def person_label(user: User | None) -> str | None:
    """How a person is printed as application owner or IT support: "<Sub Directorate> - <name>"
    (the department when HR has no sub directorate)."""
    if user is None:
        return None
    name = user.display_name or user.email
    unit = user.sub_directorate or user.department
    return f"{unit} - {name}" if unit else name


def apply_people(assessment: SccaAssessment) -> None:
    """The workbook's roles: the assessor is the application owner and the contributor is the
    IT support, so both fields follow the two people and are never typed."""
    assessor = assessment.created_by
    if assessor is not None:
        assessment.application_owner = person_label(assessor)
        assessment.application_owner_user = assessor
    assessment.it_support = person_label(assessment.contributor)


def open_for_application(assessment: SccaAssessment) -> SccaAssessment | None:
    """A draft or in-approval SCCA of the same application, other than this one."""
    code = (assessment.application_code or "").strip().lower()
    same = (
        func.lower(func.trim(SccaAssessment.application_code)) == code
        if code
        else func.lower(func.trim(SccaAssessment.application_name))
        == assessment.application_name.strip().lower()
    )
    return db.session.scalars(
        db.select(SccaAssessment)
        .where(same, SccaAssessment.status != "final", SccaAssessment.id != assessment.id)
        .order_by(SccaAssessment.id.desc())
    ).first()


class RenewalExists(Conflict):
    """The application already has an open SCCA; `open_id` says which."""

    def __init__(self, open_assessment: SccaAssessment):
        super().__init__(
            f"{open_assessment.ref_no or 'An SCCA'} is already open for this application."
        )
        self.open_id = open_assessment.id
        self.open_ref_no = open_assessment.ref_no


def _window_detail(assessment: SccaAssessment) -> dict:
    """The SCCA's history says what it started under (assessment windows)."""
    exception = assessment.window_exception
    return {
        "window": assessment.window.name if assessment.window else None,
        "window_exception_id": exception.id if exception else None,
        "window_exception_note": exception.note if exception else None,
        "edit_until": assessment.edit_until.isoformat() if assessment.edit_until else None,
    }


def renewal_opens_on(assessment: SccaAssessment) -> date | None:
    if assessment.due_date is None:
        return None
    return assessment.due_date - timedelta(days=RENEWAL_WINDOW_DAYS)


def renew(
    source: SccaAssessment,
    version: SccaFormulaVersion,
    user: User | None,
    *,
    contributor: User | None = None,
    generated: bool = False,
    check_window: bool = True,
) -> SccaAssessment:
    """Start the next SCCA of an application from its final one: a new Annual review draft with
    the same application tab, ratings, interdependencies, recovery values and signers. An annual
    review can start at any time, unless the reason is "Windows only" (assessment windows).

    *Start renewal* (the SCCA's assessor or contributor) keeps the other editor as contributor.
    *Generate annual review* (Monitoring > Renewals, `generated`) makes the user who generates it
    the assessor, with the contributor they picked."""
    if source.status != "final":
        raise Conflict("Only a final SCCA can be renewed.")
    if not generated and not access.is_editor(source, user):
        raise Forbidden("Only the assessor or the contributor starts a renewal.")
    existing = open_for_application(source)
    if existing is not None:
        raise RenewalExists(existing)

    config = load_config(version)
    cfg = scca_config.for_version(version)
    assessment = SccaAssessment(
        formula_version=version, created_by=user, updated_by=user, renewal_of=source
    )
    for field in APPLICATION_FIELDS:
        setattr(assessment, field, getattr(source, field))
    assessment.application = source.application
    if source.application is not None:
        assessment.application_code = source.application.application_code
        assessment.application_name = source.application.application_name
    assessment.application_owner_user_id = source.application_owner_user_id
    assessment.assessment_reason = renewal_reason(cfg)
    assessment.assessment_date = local_today()
    # An Annual review marked "Windows only" starts in a window or under an exception.
    if check_window:
        windows.stamp(assessment, windows.check_start(cfg, assessment))
    _assign_creator(assessment, user)
    if generated:
        other = contributor
    else:
        other = (
            source.created_by
            if source.contributor_id == (user.id if user else None)
            else source.contributor
        )
    if other is not None and other.id != (user.id if user else None) and can_take_part(other):
        assessment.contributor = other
    apply_people(assessment)
    _apply_due_date(assessment, required=True, cfg=cfg)
    assessment.ref_no = _next_ref_no(assessment.assessment_date)

    codes = {question.code for question in version.questions}
    answers = [
        AnswerIn(code=row.question.code, rating=row.rating, justification=row.justification)
        for row in source.answers
        if row.question.code in codes
    ]
    if answers:
        try:
            _upsert_answers(assessment, answers, config)
        except ValidationFailed:
            assessment.answers = []  # a rating the new formula no longer allows: rate again
    _replace_interdependencies(
        assessment,
        [
            InterdependencyIn(
                **{
                    field: getattr(row, field)
                    for field in InterdependencyIn.model_fields
                    if field != "gaps"
                }
            )
            for row in source.interdependencies
        ],
        cfg,
        [row.source_assessment_id for row in source.interdependencies],
    )
    assessment.recovery_values = [
        SccaRecoveryValue(
            kind=row.kind,
            **{field: getattr(row, field) for field in RECOVERY_COPY_FIELDS},
        )
        for row in source.recovery_values
    ]
    _refresh_interdependency_gaps(assessment, cfg)
    # The new editors can't sign their own SCCA: their old steps are left to assign again.
    editors = {
        user.id if user else None,
        assessment.contributor.id if assessment.contributor else None,
    }
    for row in source.signoffs:
        step = cfg.step(row.role)
        if step is None or step.signer_mode == "fixed" or row.user is None:
            continue
        if row.user_id in editors:
            continue
        if signers.signer_problem(step, row.user) is None:
            signoff = SccaSignoff(role=row.role)
            signers.fill(signoff, row.user)
            assessment.signoffs.append(signoff)
    signers.prefill(assessment, cfg)
    _recompute(assessment, config)

    db.session.add(assessment)
    db.session.flush()
    activity.log(
        "renewal_generated" if generated else "renewal_started",
        assessment,
        user,
        renewal_of=source.ref_no,
        renewal_of_id=source.id,
        category_to=assessment.final_category,
        **_window_detail(assessment),
    )
    db.session.commit()
    return assessment


can_take_part = signers.can_take_part


def renewal_reason(cfg) -> str | None:
    """The reason a renewal starts with: the first item marked `renewal`."""
    return next(
        (item.code for item in cfg.items("assessment_reason") if item.attrs.get("renewal")),
        None,
    )


def set_contributor(assessment: SccaAssessment, user_id: int | None, actor: User | None) -> None:
    """The one extra person who can edit the assessment with the assessor."""
    if user_id is None:
        assessment.contributor = None
        return
    contributor = db.session.get(User, user_id)
    if contributor is None:
        raise ValidationFailed({"contributor_id": "Unknown user."})
    if contributor.id != assessment.contributor_id and not can_take_part(contributor):
        raise ValidationFailed({"contributor_id": NO_ACCESS})
    creator_id = assessment.created_by_id or (actor.id if actor else None)
    if contributor.id == creator_id:
        raise ValidationFailed({"contributor_id": "The assessor is already an editor."})
    signs = [row for row in assessment.signoffs if row.user_id == contributor.id]
    if signs:
        cfg = scca_config.for_assessment(assessment)
        steps = ", ".join(_step_title(cfg, row.role) for row in signs)
        raise ValidationFailed(
            {
                "contributor_id": f"This user signs {steps}, and nobody signs their own SCCA."
                " Pick another contributor, or another signer for that step first."
            }
        )
    assessment.contributor = contributor


def _step_title(cfg, role: str) -> str:
    step = cfg.step(role)
    return step.title if step is not None else role


def _save(assessment: SccaAssessment, user: User | None) -> SccaAssessment:
    assessment.updated_by = user
    db.session.commit()
    return assessment


def _apply_fields(assessment: SccaAssessment, data: AssessmentUpdate, cfg) -> None:
    fields = data.model_fields_set - CHILD_FIELDS - LOCKED_FIELDS
    errors = {}
    for field in fields & CHOICE_FIELDS.keys():
        error = cfg.check(CHOICE_FIELDS[field], getattr(data, field), getattr(assessment, field))
        if error:
            errors[field] = error
    if errors:
        raise ValidationFailed(errors)
    for field in fields:
        setattr(assessment, field, getattr(data, field))
    if data.recovery_values is not None:
        validate_recovery_values(data.recovery_values, cfg, assessment.recovery_values)
        _upsert_children(
            assessment, "recovery_values", data.recovery_values, SccaRecoveryValue, "kind"
        )
        _refresh_interdependency_gaps(assessment, cfg)
    if data.signoffs is not None:
        _set_signoffs(assessment, data.signoffs, cfg)
    if assessment.override_type is None:
        assessment.override_category = None


def _upsert_children(assessment: SccaAssessment, field: str, items: list, model, key: str) -> None:
    _reject_duplicates(field, [getattr(item, key) for item in items])
    rows = getattr(assessment, field)
    existing = {getattr(row, key): row for row in rows}
    for item in items:
        values = item.model_dump()
        row = existing.get(values[key])
        if row is None:
            rows.append(model(**values))
        else:
            for name, value in values.items():
                setattr(row, name, value)


def _set_signoffs(assessment: SccaAssessment, items: list[SignoffIn], cfg) -> None:
    """Assign a user to each sign-off step; name, designation and sub-directorate are copied
    from their directory profile so the reports keep them even if the profile changes.
    Fixed steps are set by BCM (SCCA configuration > Sign-off steps), so an unchanged fixed step in
    the body is ignored and a change is refused."""
    _reject_duplicates("signoffs", [item.role for item in items])
    existing = {row.role: row for row in assessment.signoffs}
    editors = access.editor_ids(assessment)
    errors = {}
    for index, item in enumerate(items):
        step = cfg.step(item.role)
        if step is None:
            errors[f"signoffs.{index}.role"] = "Not a sign-off step of this SCCA version."
            continue
        row = existing.get(item.role)
        if step.signer_mode == "fixed":
            if item.user_id != (row.user_id if row else None):
                errors[f"signoffs.{index}.user_id"] = (
                    f"{step.title} has a fixed signer set by BCM. It can't be changed here."
                )
            continue
        user = db.session.get(User, item.user_id) if item.user_id is not None else None
        if item.user_id is not None and user is None:
            errors[f"signoffs.{index}.user_id"] = "Unknown user."
            continue
        if user is not None and user.id in editors:
            errors[f"signoffs.{index}.user_id"] = OWN_SIGNOFF
            continue
        if user is not None and (row is None or row.user_id != user.id):
            problem = signers.signer_problem(step, user)
            if problem:
                errors[f"signoffs.{index}.user_id"] = problem
                continue
        if row is None:
            row = SccaSignoff(role=item.role)
            assessment.signoffs.append(row)
        signers.fill(row, user)
    if errors:
        raise ValidationFailed(errors)


def _upsert_answers(
    assessment: SccaAssessment, answers: list[AnswerIn], config: FormulaConfig
) -> None:
    _reject_duplicates("answers", [a.code for a in answers])
    errors = validate_ratings(config, {a.code: a.rating for a in answers})
    if errors:
        raise ValidationFailed({f"answers.{code}": msg for code, msg in errors.items()})

    questions = {q.code: q for q in assessment.formula_version.questions}
    existing = {row.question.code: row for row in assessment.answers}
    for answer in answers:
        row = existing.get(answer.code)
        if row is None:
            row = SccaAnswer(question=questions[answer.code])
            assessment.answers.append(row)
        row.rating = answer.rating
        if "justification" in answer.model_fields_set:
            row.justification = answer.justification


def _committed_rto(assessment: SccaAssessment) -> str | None:
    return next(
        (row.rto for row in assessment.recovery_values if row.kind == "current_it"),
        None,
    )


def _interdependency_gap_values(row: SccaInterdependency) -> dict:
    return {
        "system_name": row.system_name,
        "processing_mode": row.processing_mode,
        "criticality_category": row.criticality_category,
        "rto": row.rto,
        "rpo": row.rpo,
        "dr_capacity": row.dr_capacity,
        "dependency": row.dependency,
        "workaround": row.workaround,
    }


def _refresh_interdependency_gaps(assessment: SccaAssessment, cfg=None) -> None:
    committed_rto = _committed_rto(assessment)
    for row in assessment.interdependencies:
        row.gaps = interdependency_gaps(_interdependency_gap_values(row), committed_rto, cfg)


def _replace_interdependencies(
    assessment: SccaAssessment,
    items: list[InterdependencyIn],
    cfg=None,
    sources: list[int | None] | None = None,
) -> None:
    committed_rto = _committed_rto(assessment)
    seq = Counter()
    rows = []
    for index, item in enumerate(items):
        seq[item.direction] += 1
        values = item.model_dump()
        values["gaps"] = interdependency_gaps(values, committed_rto, cfg)
        source = sources[index] if sources and index < len(sources) else None
        rows.append(
            SccaInterdependency(seq=seq[item.direction], source_assessment_id=source, **values)
        )
    assessment.interdependencies = rows


def _recompute(assessment: SccaAssessment, config: FormulaConfig) -> None:
    ratings = {row.question.code: row.rating for row in assessment.answers}
    result = calculate(config, ratings)
    for field in RESULT_FIELDS:
        setattr(assessment, field, getattr(result, field) if result else None)
    assessment.computed_category = result.category if result else None
    assessment.calculated_at = datetime.now(UTC).replace(tzinfo=None) if result else None
    assessment.final_category = (
        assessment.override_category if assessment.override_type else assessment.computed_category
    )
    if assessment.status in (None, "draft"):  # None: being created
        apply_cimbn_standard(assessment)
        dr.apply_to(assessment)


# The CIMBN recovery architecture standard block follows the configuration (read-only on the
# Recovery tab); its RPO is still the assessor's.
CIMBN_STANDARD_FIELDS = ("availability_sla", "rto", "rpo", "ha", "dr_capacity", "dr_type")
RECOVERY_VALUE_FIELDS = (
    "availability_sla",
    "mtd",
    "rto",
    "rpo",
    "ha",
    "dr_capacity",
    "instance_type",
    "dr_type",
)


def _number_text(value) -> str | None:
    if value is None:
        return None
    number = float(value)
    return str(int(number)) if number == int(number) else str(number)


def cimbn_standard_values(version: SccaFormulaVersion, category: str | None) -> dict:
    """The CIMBN block's values for a final category in `version` (all None without one)."""
    standard = next(
        (row for row in version.recovery_standards if category and row.category == category),
        None,
    )
    if standard is None:
        return dict.fromkeys(CIMBN_STANDARD_FIELDS)
    return {
        "availability_sla": _number_text(standard.uptime_min_pct),
        "rto": _number_text(standard.rto_to_h),
        "rpo": standard.rpo or None,
        "ha": standard.ha or None,
        "dr_capacity": standard.dr_capacity or None,
        "dr_type": standard.dr_type or None,
    }


def apply_cimbn_standard(assessment: SccaAssessment) -> None:
    """The CIMBN block is the standard of the SCCA's final category and version (SCCA
    configuration > Formula), read-only: what a client sends is replaced. A value the standard
    doesn't set is empty; the block's other fields are cleared."""
    values = cimbn_standard_values(assessment.formula_version, assessment.final_category)
    row = next((r for r in assessment.recovery_values if r.kind == "cimbn_standard"), None)
    if row is None:
        if all(value is None for value in values.values()):
            return
        row = SccaRecoveryValue(kind="cimbn_standard")
        assessment.recovery_values.append(row)
    for field in RECOVERY_VALUE_FIELDS:
        setattr(row, field, values.get(field))


def _assign_creator(assessment: SccaAssessment, user: User | None) -> None:
    assessment.assessor = (user.display_name if user and user.display_name else None) or (
        user.email if user else None
    )


def _add_months(value: date, months: int) -> date:
    index = value.month - 1 + months
    year, month = value.year + index // 12, index % 12 + 1
    for day in (value.day, 30, 29, 28):
        try:
            return value.replace(year=year, month=month, day=day)
        except ValueError:
            continue
    return value.replace(year=year, month=month, day=28)


def _period(months: int) -> str:
    if months % 12 == 0:
        years = months // 12
        return f"{years} year" + ("s" if years != 1 else "")
    return f"{months} months"


REQUIRED_HEADER_LABELS = {
    "application_code": "application code",
    "application_name": "application name",
    "assessment_reason": "reason",
    "assessment_date": "assessment date",
    "application_owner": "application owner",
    "country": "country",
    "vendor_name": "vendor",
    "business_stakeholders": "business stakeholder",
    "deployment_model": "deployment model",
    "customer_facing": "customer facing",
    "business_days": "business days",
    "business_hours": "business hours",
}


def missing_header_fields(assessment: SccaAssessment) -> list[str]:
    """Labels of the required Application-tab fields that are still empty."""
    return [
        label
        for field, label in REQUIRED_HEADER_LABELS.items()
        if getattr(assessment, field) is None or getattr(assessment, field) == ""
    ]


def override_problems(assessment: SccaAssessment) -> dict[str, str]:
    try:
        _validate_override(assessment)
    except ValidationFailed as error:
        return error.details
    return {}


def _apply_due_date(
    assessment: SccaAssessment, required: bool, cfg=None, lenient: bool = False
) -> None:
    """`lenient` (a migrated workbook): the renewal date is the standard period after the
    assessment date unless one was given; none of the custom-date rules."""
    errors = {}
    if required:
        checks = {
            "application_code": assessment.application_code,
            "application_name": assessment.application_name,
            "assessment_reason": assessment.assessment_reason,
            "assessment_date": assessment.assessment_date,
            "application_owner": assessment.application_owner,
            # IT support follows the contributor (optional).
            "business_stakeholders": assessment.business_stakeholders,
            "country": assessment.country,
            "vendor_name": assessment.vendor_name,
            "deployment_model": assessment.deployment_model,
            "customer_facing": assessment.customer_facing,
            "business_days": assessment.business_days,
            "business_hours": assessment.business_hours,
        }
        for field, value in checks.items():
            if value is None or value == "":
                errors[field] = "Required."
    if errors:
        raise ValidationFailed(errors)
    if not assessment.assessment_date or not assessment.assessment_reason:
        return

    cfg = cfg or scca_config.for_assessment(assessment)
    months = cfg.renewal_months
    standard = _add_months(assessment.assessment_date, months)
    reason = assessment.assessment_reason
    if lenient:
        assessment.due_date = assessment.due_date or standard
        return
    if not cfg.attr("assessment_reason", reason, "custom_due_date", False):
        assessment.due_date = standard
        return
    chosen = assessment.due_date
    label = cfg.label("assessment_reason", reason).lower()
    if chosen is None:
        raise ValidationFailed(
            {"due_date": f"Required for a {label}. It can be sooner than {_period(months)}."}
        )
    if chosen < assessment.assessment_date:
        raise ValidationFailed({"due_date": "Cannot be before the assessment date."})
    if chosen > standard:
        raise ValidationFailed(
            {"due_date": f"Cannot be later than {_period(months)} after the assessment date."}
        )
    assessment.due_date = chosen


def _next_ref_no(on: date) -> str:
    prefix = f"SCCA-{on.year}-"
    latest = db.session.scalar(
        db.select(SccaAssessment.ref_no)
        .where(SccaAssessment.ref_no.like(f"{prefix}%"))
        .order_by(SccaAssessment.ref_no.desc())
        .limit(1)
    )
    number = int(latest.rsplit("-", 1)[-1]) + 1 if latest else 1
    return f"{prefix}{number:04d}"


def _validate_override(assessment: SccaAssessment) -> None:
    kind = assessment.override_type
    if kind is None:
        return
    errors = {}
    if not assessment.override_category:
        errors["override_category"] = f"Required for a {kind}."
    if not assessment.justification:
        errors["justification"] = f"Required for a {kind}."
    if not assessment.cim_ref_no:
        errors["cim_ref_no"] = "Required for an upgrade or downgrade."

    computed = assessment.computed_category
    if assessment.override_category and computed:
        change = CATEGORY_RANK[assessment.override_category] - CATEGORY_RANK[computed]
        if (kind == "upgrade" and change <= 0) or (kind == "downgrade" and change >= 0):
            direction = "higher" if kind == "upgrade" else "lower"
            errors["override_category"] = f"Must be {direction} than {computed}."
    if errors:
        raise ValidationFailed(errors)


def _reject_duplicates(field: str, keys: list[str]) -> None:
    duplicates = sorted(key for key, count in Counter(keys).items() if count > 1)
    if duplicates:
        raise ValidationFailed({field: f"Duplicate entries: {', '.join(duplicates)}."})


def move_version(
    assessment: SccaAssessment, version: SccaFormulaVersion, user: User | None
) -> list[str]:
    """Move a draft to `version` (the active one). Ratings, choices and sign-off steps the new
    version no longer has are cleared; the returned list names them, for the editor to redo."""
    if assessment.status != "draft":
        raise Conflict("Only a draft can move to another configuration version.")
    if assessment.formula_version_id == version.id:
        raise Conflict(f"This SCCA already uses {version.code}.")
    before, category = activity.snapshot(assessment), assessment.final_category
    old_code = assessment.formula_version.code
    cfg = scca_config.for_version(version)
    config = load_config(version)
    cleared: list[str] = []

    questions = {q.code: q for q in version.questions}
    kept = []
    for row in assessment.answers:
        code = row.question.code
        target = questions.get(code)
        if target is None or row.rating not in config.allowed_ratings.get(code, ()):
            cleared.append(f"Rating {code}")
            continue
        kept.append(SccaAnswer(question=target, rating=row.rating, justification=row.justification))
    assessment.answers = kept

    for field, name in CHOICE_FIELDS.items():
        value = getattr(assessment, field)
        if value and value not in cfg.codes(name):
            cleared.append(REQUIRED_HEADER_LABELS.get(field, field).capitalize())
            setattr(assessment, field, None)
    from .recovery import FIELD_LISTS

    for row in assessment.recovery_values:
        for field, name in FIELD_LISTS.items():
            value = getattr(row, field)
            if value and value not in cfg.codes(name):
                cleared.append(f"Recovery {field.replace('_', ' ')} ({row.kind})")
                setattr(row, field, None)
        if (
            row.kind == "final"
            and row.dr_capacity
            and row.dr_capacity not in cfg.codes("dr_capacity")
        ):
            cleared.append("Recovery DR capacity (final)")
            row.dr_capacity = None
    for row in assessment.interdependencies:
        for field, name in (
            ("rto", "hours"),
            ("rpo", "rpo"),
            ("processing_mode", "processing_mode"),
            ("dependency", "dependency"),
        ):
            value = getattr(row, field)
            if value and value not in cfg.codes(name):
                cleared.append(f"Interdependency {row.system_name}: {field.replace('_', ' ')}")
                setattr(row, field, None)

    steps = set(cfg.step_codes)
    for row in list(assessment.signoffs):
        step = cfg.step(row.role)
        if row.role not in steps:
            assessment.signoffs.remove(row)
            if row.user_id:
                cleared.append(f"Sign-off {scca_config.step_title(row.role)}")
        elif row.user is not None and step.signer_mode != "fixed":
            if signers.signer_problem(step, row.user) is not None:
                signers.fill(row, None)
                cleared.append(f"Sign-off {step.title}")
        row.skipped = False

    assessment.formula_version = version
    scca_config.forget()
    signers.prefill(assessment, cfg)
    _refresh_interdependency_gaps(assessment, cfg)
    if assessment.assessment_date and assessment.assessment_reason:
        try:
            _apply_due_date(assessment, required=False, cfg=cfg)
        except ValidationFailed:
            assessment.due_date = None
            cleared.append("Renewal date")
    _recompute(assessment, config)
    activity.log(
        "version_moved",
        assessment,
        user,
        from_version=old_code,
        to_version=version.code,
        cleared=cleared,
    )
    activity.log_changes("updated", assessment, user, before, category)
    _save(assessment, user)
    return cleared
