import dataclasses
from datetime import date, datetime
from decimal import Decimal
from io import BytesIO

from flask import abort, jsonify, request, send_file
from werkzeug.exceptions import Conflict

from ...auth import current_permissions, current_user, require_permission
from ...errors import ValidationFailed
from ...extensions import db
from ...models import SccaAssessment, SccaAttachment, SccaFormulaVersion, User
from ...models.scca import CATEGORIES, STATUSES
from ...schemas.scca.assessment import (
    AnswersIn,
    AssessmentCreate,
    AssessmentUpdate,
    CalculateIn,
    CommentIn,
    DecisionIn,
    InterdependenciesIn,
)
from ...services.admin import applications
from ...services.scca import (
    access,
    activity,
    approval,
    assessments,
    dr,
    reports,
    revision,
    scope,
    signers,
    windows,
)
from ...services.scca import config as scca_config
from ...services.scca.calculator import Result, calculate, missing_codes, validate_ratings
from ...services.scca.formula import active_version, load_config, version_by_code
from ...services.scca.roles import role_title
from ...services.scca.workdays import local_today, now_utc, working_days_between
from .. import api_bp

HEADER_FIELDS = (
    "ref_no",
    "application_id",
    "application_code",
    "application_name",
    "application_description",
    "assessment_reason",
    "application_owner",
    "it_support",
    "business_stakeholders",
    "assessor",
    "contributor_id",
    "country",
    "vendor_name",
    "deployment_model",
    "customer_facing",
    "business_days",
    "business_hours",
    "due_date",
    "override_type",
    "override_category",
    "justification",
    "cim_ref_no",
    "dr_alt_process",
    "dr_alt_process_note",
    "dr_business_accepts",
    "dr_accept_note",
    "dr_accepted_by",
)
RECOVERY_FIELDS = (
    "kind",
    "availability_sla",
    "mtd",
    "rto",
    "rpo",
    "ha",
    "dr_capacity",
    "instance_type",
    "dr_type",
)
INTERDEPENDENCY_FIELDS = (
    "direction",
    "seq",
    "application_id",
    "system_name",
    "criticality_category",
    "rto",
    "rpo",
    "dr_capacity",
    "processing_mode",
    "dependency",
    "workaround",
    "gaps",
    "gaps_note",
)
SIGNOFF_FIELDS = (
    "role",
    "user_id",
    "name",
    "designation",
    "sub_dir",
    "status",
    "decided_at",
    "decision_note",
)
APPROVAL_FIELDS = ("status", "pending_role", "submitted_at", "finalised_at")


def _json(value):
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, datetime):
        return value.isoformat() + "Z"
    if isinstance(value, date):
        return value.isoformat()
    return value


def _pick(obj, fields) -> dict:
    return {field: _json(getattr(obj, field)) for field in fields}


def _body(schema):
    return schema.model_validate(request.get_json(silent=True) or {})


def _active_version() -> SccaFormulaVersion:
    version = active_version()
    if version is None:
        abort(503)
    return version


def _version_param() -> SccaFormulaVersion:
    """The version named by `?version=` (a draft only for `scca.config.view`), else the
    active one."""
    code = request.args.get("version")
    if not code:
        return _active_version()
    version = version_by_code(code)
    if version is None:
        abort(404)
    if version.status == "draft" and "scca.config.view" not in _roles():
        abort(404)
    return version


def _current_user() -> User | None:
    return current_user()


def _roles() -> list[str]:
    """The signed-in user's permission codes (SCCA access rules read `scca.view_all`)."""
    return current_permissions()


def _get(assessment_id: int) -> SccaAssessment:
    """The assessment, if this user may open it (403 otherwise)."""
    assessment = db.get_or_404(SccaAssessment, assessment_id)
    if not access.permissions(assessment, _current_user(), _roles()).can_view:
        abort(403)
    return assessment


def _get_editable(assessment_id: int) -> SccaAssessment:
    """The assessment, if this user may change it now: 403 for others, 409 once submitted."""
    assessment = _get(assessment_id)
    user = _current_user()
    if not access.is_editor(assessment, user):
        abort(403)
    if assessment.status != "draft":
        raise Conflict("The assessment is in approval or final and can't be changed.")
    windows.ensure_editable(assessment)
    return assessment


def _person(user: User | None) -> dict | None:
    if user is None:
        return None
    return {
        "id": user.id,
        "display_name": user.display_name,
        "email": user.email,
        "job_title": user.job_title,
        "department": user.department,
    }


def _result(source: Result | SccaAssessment) -> dict:
    fields = {
        "confidentiality_score": source.confidentiality_score,
        "confidentiality_weight_set": source.confidentiality_weight_set,
        "integrity_score": source.integrity_score,
        "availability_score": source.availability_score,
        "cia_score": source.cia_score,
        "cia_level": source.cia_level,
        "poloss_score": source.poloss_score,
        "poloss_weight_set": source.poloss_weight_set,
        "poloss_level": source.poloss_level,
    }
    return {name: _json(value) for name, value in fields.items()}


def _summary(assessment: SccaAssessment, states: dict[int, str] | None = None) -> dict:
    return {
        "id": assessment.id,
        "ref_no": assessment.ref_no,
        "application_id": assessment.application_id,
        "application_code": assessment.application_code,
        "application_name": assessment.application_name,
        "assessment_reason": assessment.assessment_reason,
        "application_owner": assessment.application_owner,
        "assessment_date": _json(assessment.assessment_date),
        "due_date": _json(assessment.due_date),
        "computed_category": assessment.computed_category,
        "final_category": assessment.final_category,
        "is_complete": assessment.calculated_at is not None,
        "status": assessment.status,
        **revision.fields(revision.state(assessment, states)),
        "migrated": assessment.migrated_at is not None,
        "pending_role": assessment.pending_role,
        "pending_step": role_title(assessment.pending_role, assessment) or None,
        "waiting_for_me": access.is_pending_approver(assessment, _current_user()),
        "created_by": assessment.created_by.display_name if assessment.created_by else None,
        "assessor": assessment.assessor
        or (assessment.created_by.display_name if assessment.created_by else None),
        "updated_at": _json(assessment.updated_at),
        "my_role": _my_role(assessment, directorate=True),
        "next_step": _next_step(assessment),
        "renewal_of": _ref(assessment.renewal_of),
        # Assessment windows: a draft's last day to change and submit, and its phase (open,
        # grace or closed: read-only). Null when nothing limits it.
        "edit_until": _json(assessment.edit_until),
        "window_phase": _window_phase(assessment),
    }


def _window_phase(assessment: SccaAssessment) -> str | None:
    if assessment.status != "draft" or assessment.edit_until is None:
        return None
    return (windows.state(assessment) or {}).get("phase")


def _interdependency_source(row) -> dict:
    """The row's application code and the final SCCA its category, RTO, RPO and DR capacity
    were taken from (null when the assessor entered them)."""
    source = row.source
    return {
        "application_code": row.application.application_code if row.application else None,
        "source": (
            {
                "id": source.id,
                "ref_no": source.ref_no,
                "finalised_at": _json(source.finalised_at),
                "final_category": source.final_category,
            }
            if source is not None
            else None
        ),
    }


def _migrated(assessment: SccaAssessment) -> dict | None:
    """How a migrated SCCA came in (Administration > SCCA migration), else null."""
    if assessment.migrated_at is None:
        return None
    source = db.session.scalars(
        db.select(SccaAttachment).where(
            SccaAttachment.assessment_id == assessment.id,
            SccaAttachment.purpose == "migration_source",
        )
    ).first()
    return {
        "at": _json(assessment.migrated_at),
        "approved_outside_on": _json(assessment.approved_outside_on),
        "record_only": bool(assessment.record_only),
        "workbook": (
            {"id": source.id, "filename": source.filename, "size": source.size}
            if source is not None
            else None
        ),
    }


def _ref(assessment: SccaAssessment | None) -> dict | None:
    if assessment is None:
        return None
    return {
        "id": assessment.id,
        "ref_no": assessment.ref_no,
        "status": assessment.status,
        **revision.fields(revision.state(assessment)),
        "finalised_at": _json(assessment.finalised_at),
    }


def _my_role(assessment: SccaAssessment, directorate: bool = False) -> str | None:
    """assessor, contributor, or (Manage list) `directorate` for a generated annual review the
    user's access scope lets them see read-only."""
    user = _current_user()
    if access.is_assessor(assessment, user):
        return "assessor"
    if user is not None and assessment.contributor_id == user.id:
        return "contributor"
    if directorate and scope.can_view_draft(assessment, user, _roles()):
        return "directorate"
    return None


def _previous_final(assessment: SccaAssessment) -> SccaAssessment | None:
    """The application's latest final SCCA other than this one (the renewal alert's “Previous
    final characteristics”)."""
    if assessment.application_id is None:
        return None
    return db.session.scalars(
        db.select(SccaAssessment)
        .where(
            SccaAssessment.application_id == assessment.application_id,
            SccaAssessment.status == "final",
            SccaAssessment.id != assessment.id,
        )
        .order_by(SccaAssessment.finalised_at.desc(), SccaAssessment.id.desc())
        .limit(1)
    ).first()


def _renewal(assessment: SccaAssessment) -> SccaAssessment | None:
    return db.session.scalars(
        db.select(SccaAssessment)
        .where(SccaAssessment.renewal_of_id == assessment.id)
        .order_by(SccaAssessment.id.desc())
    ).first()


def _next_step(assessment: SccaAssessment) -> str | None:
    """What the assessor should do next, in a few words (Manage list)."""
    if assessment.status == "in_approval":
        step = next(
            (row for row in assessment.signoffs if row.role == assessment.pending_role), None
        )
        days = working_days_between(
            (step.pending_since if step else None) or assessment.submitted_at, now_utc()
        )
        who = f" ({step.name})" if step and step.name else ""
        plural = "" if days == 1 else "s"
        title = role_title(assessment.pending_role, assessment)
        return f"Waiting: {title}{who}, {days} working day{plural}"
    if assessment.status == "final":
        if assessment.due_date is None:
            return None
        if _renewal(assessment) is not None:
            return "Renewal started"
        days = (assessment.due_date - local_today()).days
        if days < 0:
            return f"Renewal overdue by {-days} days"
        if days <= assessments.RENEWAL_WINDOW_DAYS:
            return f"Renewal due in {days} days"
        return None
    rejected = next((row for row in assessment.signoffs if row.status == "rejected"), None)
    if rejected is not None:
        return f"Rejected at {role_title(rejected.role, assessment)}: fix and resubmit"
    if assessment.calculated_at is None:
        return f"Rate all {len(assessment.formula_version.questions)} questions"
    cfg = scca_config.for_assessment(assessment)
    assigned = {row.role for row in assessment.signoffs if row.user_id}
    if any(
        step.mandatory and step.signer_mode != "fixed" and step.code not in assigned
        for step in cfg.steps
    ):
        return "Assign sign-off users"
    return "Ready to submit"


def _detail(assessment: SccaAssessment) -> dict:
    answers = sorted(assessment.answers, key=lambda row: row.question.sort_order)
    permissions = access.permissions(assessment, _current_user(), _roles())
    window = windows.state(assessment)
    if window is not None and window["phase"] == "closed":
        # Past its window and grace: read-only until a new window or an exception.
        permissions = dataclasses.replace(permissions, can_edit=False, can_submit=False)
    cfg = scca_config.for_assessment(assessment)
    order = {code: index for index, code in enumerate(cfg.step_codes)}
    latest = active_version()
    return {
        "id": assessment.id,
        "permissions": permissions.as_dict(),
        "my_role": _my_role(assessment),
        "formula_version": assessment.formula_version.code,
        # A draft on an older version can move to the active one (POST .../move-version).
        "latest_version": latest.code if latest is not None else None,
        "can_move_version": bool(
            permissions.can_edit
            and latest is not None
            and latest.id != assessment.formula_version_id
        ),
        **_pick(assessment, HEADER_FIELDS),
        **_pick(assessment, APPROVAL_FIELDS),
        "dr_decision": dr.current(assessment),
        "window": window,
        **revision.fields(revision.state(assessment)),
        "migrated": _migrated(assessment),
        "assessor_user": _person(assessment.created_by),
        "contributor": _person(assessment.contributor),
        "assessment_date": _json(assessment.assessment_date),
        "answers": [
            {"code": row.question.code, "rating": row.rating, "justification": row.justification}
            for row in answers
        ],
        "missing_answers": missing_codes(
            load_config(assessment.formula_version),
            {row.question.code: row.rating for row in answers},
        ),
        "result": {
            **_result(assessment),
            "computed_category": assessment.computed_category,
            "final_category": assessment.final_category,
            "calculated_at": _json(assessment.calculated_at),
        },
        "interdependencies": [
            {**_pick(row, INTERDEPENDENCY_FIELDS), **_interdependency_source(row)}
            for row in assessment.interdependencies
        ],
        "recovery_values": [_pick(row, RECOVERY_FIELDS) for row in assessment.recovery_values],
        "signoffs": [
            {
                **_pick(row, SIGNOFF_FIELDS),
                "skipped": bool(row.skipped),
                "email": row.user.email if row.user else None,
                "pending_since": _json(row.pending_since),
                "on_behalf_by": (
                    row.on_behalf_by.display_name or row.on_behalf_by.email
                    if row.on_behalf_by
                    else None
                ),
                "attachment": _attachment(row.attachment),
            }
            for row in sorted(assessment.signoffs, key=lambda r: order.get(r.role, 99))
        ],
        "comments": [
            {
                "id": comment.id,
                "tab": comment.tab,
                "body": comment.body,
                "author": comment.author.display_name if comment.author else None,
                "author_role": comment.author_role,
                "created_at": _json(comment.created_at),
            }
            for comment in assessment.comments
        ],
        "events": [
            {
                "action": event.action,
                "role": event.role,
                "actor": event.actor.display_name if event.actor else None,
                "note": event.note,
                "from_user": event.from_user.display_name if event.from_user else None,
                "to_user": event.to_user.display_name if event.to_user else None,
                "attachment": _attachment(event.attachment),
                "created_at": _json(event.created_at),
            }
            for event in assessment.events
        ],
        "renewal_of": _ref(assessment.renewal_of),
        "previous_final": _ref(_previous_final(assessment)),
        "renewal": _ref(_renewal(assessment)),
        # An Annual review can start at any time (no window before the renewal date).
        "renewal_opens_on": None,
        "can_renew": _can_renew(assessment),
        "created_by": assessment.created_by.display_name if assessment.created_by else None,
        "updated_by": assessment.updated_by.display_name if assessment.updated_by else None,
        "created_at": _json(assessment.created_at),
        "updated_at": _json(assessment.updated_at),
    }


def _attachment(row) -> dict | None:
    if row is None:
        return None
    return {
        "id": row.id,
        "filename": row.filename,
        "content_type": row.content_type,
        "size": row.size,
        "url": f"/api/scca/assessments/{row.assessment_id}/attachments/{row.id}",
    }


def _can_renew(assessment: SccaAssessment) -> bool:
    """Start renewal shows on the application's latest final SCCA to its editors with
    `scca.create`, at any time, unless a renewal or another open SCCA already exists."""
    if assessment.status != "final" or "scca.create" not in _roles():
        return False
    if not access.is_editor(assessment, _current_user()):
        return False
    if _renewal(assessment) is not None or assessment.application_id is None:
        return False
    state = scope.app_states([assessment.application_id]).get(assessment.application_id)
    return state is not None and state.final_id == assessment.id and state.open_id is None


@api_bp.get("/scca/config")
@require_permission("scca.access")
def scca_config_get():
    """The configuration of a version (`?version=CODE`, default the active one): questions,
    guides, formula, recovery standards, choice lists, sign-off steps and rating notes, plus
    the live default and fixed signers."""
    version = _version_param()
    data = scca_config.payload(version)
    live = signers.live_signers()
    for step in data["steps"]:
        row = live.get(step["code"]) if step["signer_mode"] != "chosen" else None
        step["signer"] = _person(row.user) if row is not None and row.user else None
    return jsonify(data)


@api_bp.get("/scca/formula")
@require_permission("scca.access")
def scca_formula():
    version = _version_param()
    data = scca_config.payload(version)
    return jsonify(
        code=version.code,
        name=version.name,
        categories=list(CATEGORIES),
        questions=data["questions"],
        thresholds=data["thresholds"],
        matrix=data["matrix"],
    )


@api_bp.get("/scca/recovery-standards")
@require_permission("scca.access")
def scca_recovery_standards():
    return jsonify(items=scca_config.payload(_version_param())["recovery_standards"])


@api_bp.post("/scca/calculate")
@require_permission("scca.access")
def scca_calculate():
    version = _version_param()
    ratings = _body(CalculateIn).ratings
    config = load_config(version)
    errors = validate_ratings(config, ratings)
    if errors:
        raise ValidationFailed({f"ratings.{code}": msg for code, msg in errors.items()})
    result = calculate(config, ratings)
    body = _body(CalculateIn)
    decision = (
        dr.decide(version, result.category, body.dr_alt_process, body.dr_business_accepts)
        if result
        else None
    )
    return jsonify(
        result={**_result(result), "category": result.category} if result else None,
        missing=missing_codes(config, ratings),
        dr_decision=decision,
    )


@api_bp.get("/scca/assessments")
@require_permission("scca.access")
def scca_list_assessments():
    status = request.args.get("status") or None
    page = assessments.list_assessments(
        q=request.args.get("q", "").strip() or None,
        category=request.args.get("category") or None,
        page=request.args.get("page", 1, type=int),
        per_page=request.args.get("per_page", 20, type=int),
        user=_current_user(),
        roles=_roles(),
        status=status if status in STATUSES else None,
        waiting_for_me=request.args.get("waiting") in {"1", "true"},
        mine=request.args.get("mine") in {"1", "true"},
        needs_action=request.args.get("needs_action") in {"1", "true"},
        reason=request.args.get("reason") or None,
        sort=request.args.get("sort") or None,
        direction="asc" if request.args.get("dir") == "asc" else "desc",
    )
    known = revision.states_for(page.items)
    return jsonify(
        items=[_summary(a, known) for a in page.items],
        page=page.page,
        per_page=page.per_page,
        total=page.total,
        pages=page.pages,
    )


# Manage > Export: every SCCA the user can open (the list pages stop at 100 per page).
EXPORT_MAX_ROWS = 10_000


@api_bp.get("/scca/assessments/export.xlsx")
@require_permission("scca.access")
def scca_export_assessments():
    from io import BytesIO

    from flask import send_file

    from ...extensions import db
    from ...services.admin import audit
    from ...services.scca import monitoring
    from ...services.scca.workdays import local_today

    status = request.args.get("status") or None
    page = assessments.list_assessments(
        q=request.args.get("q", "").strip() or None,
        category=request.args.get("category") or None,
        page=1,
        per_page=EXPORT_MAX_ROWS,
        max_per_page=EXPORT_MAX_ROWS,
        user=_current_user(),
        roles=_roles(),
        status=status if status in STATUSES else None,
        waiting_for_me=request.args.get("waiting") in {"1", "true"},
        mine=request.args.get("mine") in {"1", "true"},
        needs_action=request.args.get("needs_action") in {"1", "true"},
        reason=request.args.get("reason") or None,
        sort=request.args.get("sort") or None,
        direction="asc" if request.args.get("dir") == "asc" else "desc",
    )
    known = revision.states_for(page.items)
    rows = [_summary(a, known) for a in page.items]
    role_labels = {
        "assessor": "Assessor",
        "contributor": "Contributor",
        "directorate": "Directorate (view)",
    }
    columns = [
        ("Current SCCA ref. no.", lambda r: r["ref_no"]),
        ("Application name", lambda r: r["application_name"]),
        ("Application code", lambda r: r["application_code"]),
        (
            "Status",
            lambda r: revision.status_text(r["status"], r.get("revision_state")),
        ),
        ("Assessment reason", lambda r: (r["assessment_reason"] or "").replace("_", " ")),
        ("Renews SCCA ref. no.", lambda r: (r["renewal_of"] or {}).get("ref_no")),
        ("My role", lambda r: role_labels.get(r["my_role"] or "assessor", r["my_role"])),
        ("Assessor", lambda r: r["assessor"] or r["created_by"]),
        ("Category so far", lambda r: r["final_category"] or r["computed_category"]),
        ("Renewal date", lambda r: r["due_date"]),
        ("Next step", lambda r: r["next_step"]),
        ("Last saved", lambda r: (r["updated_at"] or "")[:10] or None),
    ]
    content, count = monitoring.write_workbook("Manage SCCAs", "Manage drafts", columns, rows)
    audit.record(
        "scca.monitoring_exported",
        _current_user(),
        detail={"view": "manage", "rows": count},
    )
    db.session.commit()
    return send_file(
        BytesIO(content),
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        as_attachment=True,
        download_name=f"SCCA-manage-{local_today():%Y%m%d}.xlsx",
        max_age=0,
    )


@api_bp.get("/scca/applications")
@require_permission("scca.access")
def scca_search_applications():
    """Active applications for the Application tab's lookup, with the latest SCCA's header.

    With `?reason=`, an Annual review or a System change lists only the applications the
    user's access scope opens (all for BCM); each one says whether the reason rules let it be
    picked (`available`, `problem`: no final SCCA, an open SCCA, or overdue for a System
    change)."""
    cfg = scca_config.for_version(_active_version())
    reason = request.args.get("reason") or None
    kind = scope.reason_kind(cfg, reason)
    scoped = kind in {"annual", "change"}
    ids = scope.scoped_application_ids(_current_user(), _roles(), reason) if scoped else None
    scope_message = None
    if ids is not None and not ids:
        scope_message = (
            "Your access scope opens no applications for this reason. An Annual review or a"
            " System change is started by the D-1 and D-2 of the application's directorate"
            " (SCCA configuration > Access scope)."
        )
        return jsonify(items=[], scope_message=scope_message)
    own_id = request.args.get("assessment_id", type=int)
    rows = assessments.search_applications(request.args.get("q", "").strip() or None, ids=ids)
    states = scope.app_states([row.id for row, _ in rows]) if scoped else {}
    excepted = windows.exception_application_ids(reason) if kind == "change" else set()
    items = []
    for application, last in rows:
        header = _pick(last, assessments.APPLICATION_FIELDS) if last else {}
        state = states.get(application.id)
        problem = (
            scope.reason_problem(kind, state, own_id, application.id in excepted) if state else None
        )
        items.append(
            {
                **header,
                "directorate": application.directorate,
                "available": problem is None,
                "problem": problem,
                "renewal_status": state.status if state else None,
                "last_final": (
                    {
                        "id": state.final_id,
                        "ref_no": state.final_ref_no,
                        "finalised_at": _json(state.finalised_at),
                        "due_date": _json(state.due_date),
                    }
                    if state and state.final_id
                    else None
                ),
                "application_id": application.id,
                "application_code": application.application_code,
                "application_name": application.application_name,
                "application_description": header.get("application_description")
                or application.description,
                "category": application.category,
                "rto_hours": application.rto_hours,
                "rpo": application.rpo,
                "characteristics": applications.characteristics(application, cfg),
                "last_assessment": (
                    {
                        "id": last.id,
                        "ref_no": last.ref_no,
                        "status": last.status,
                        **revision.fields(revision.state(last)),
                        "assessment_date": _json(last.assessment_date),
                        "due_date": _json(last.due_date),
                    }
                    if last
                    else None
                ),
            }
        )
    return jsonify(items=items, scope_message=scope_message)


@api_bp.post("/scca/assessments")
@require_permission("scca.create")
def scca_create_assessment():
    data = _body(AssessmentCreate)
    assessment = assessments.create(data, _active_version(), _current_user(), _roles())
    return jsonify(_detail(assessment)), 201


@api_bp.get("/scca/assessments/<int:assessment_id>")
@require_permission("scca.access")
def scca_get_assessment(assessment_id: int):
    return jsonify(_detail(_get(assessment_id)))


@api_bp.put("/scca/assessments/<int:assessment_id>")
@require_permission("scca.access")
def scca_update_assessment(assessment_id: int):
    assessment = _get_editable(assessment_id)
    data = _body(AssessmentUpdate)
    return jsonify(_detail(assessments.update(assessment, data, _current_user(), _roles())))


@api_bp.put("/scca/assessments/<int:assessment_id>/answers")
@require_permission("scca.access")
def scca_set_answers(assessment_id: int):
    assessment = _get_editable(assessment_id)
    data = _body(AnswersIn)
    return jsonify(_detail(assessments.set_answers(assessment, data.answers, _current_user())))


@api_bp.put("/scca/assessments/<int:assessment_id>/interdependencies")
@require_permission("scca.access")
def scca_set_interdependencies(assessment_id: int):
    assessment = _get_editable(assessment_id)
    data = _body(InterdependenciesIn)
    updated = assessments.set_interdependencies(assessment, data.interdependencies, _current_user())
    return jsonify(_detail(updated))


@api_bp.post("/scca/assessments/<int:assessment_id>/move-version")
@require_permission("scca.access")
def scca_move_version(assessment_id: int):
    """Move a draft to the active configuration version (ratings the new version no longer
    allows are cleared and listed)."""
    assessment = _get_editable(assessment_id)
    cleared = assessments.move_version(assessment, _active_version(), _current_user())
    return jsonify({**_detail(assessment), "cleared": cleared})


REPORT_FORMATS = {
    "xlsx": (reports.build_excel, reports.excel.MIME_TYPE),
    "pdf": (reports.build_pdf, reports.pdf.MIME_TYPE),
}


@api_bp.get("/scca/assessments/<int:assessment_id>/report.<fmt>")
@require_permission("scca.report.download")
def scca_download_report(assessment_id: int, fmt: str):
    """The final assessment as the filled SCCA Tools workbook (.xlsx) or as a PDF."""
    if fmt not in REPORT_FORMATS:
        abort(404)
    assessment = _get(assessment_id)
    if assessment.status != "final":
        raise Conflict("Reports can be downloaded once all sign-off steps have approved.")
    build, mimetype = REPORT_FORMATS[fmt]
    filename = reports.report_filename(reports.build_report_data(assessment), fmt)
    content = build(assessment)
    activity.log("report_downloaded", assessment, _current_user(), format=fmt)
    db.session.commit()
    return send_file(
        BytesIO(content),
        mimetype=mimetype,
        as_attachment=True,
        download_name=filename,
        max_age=0,
    )


# --- approval flow and comments ---------------------------------------------------------


def _outcome(outcome: approval.Outcome):
    return jsonify({**_detail(outcome.assessment), "email_sent": outcome.email_sent})


@api_bp.post("/scca/assessments/<int:assessment_id>/submit")
@require_permission("scca.access")
def scca_submit_assessment(assessment_id: int):
    assessment = _get(assessment_id)
    return _outcome(approval.submit(assessment, _current_user(), _roles()))


@api_bp.post("/scca/assessments/<int:assessment_id>/approve")
@require_permission("scca.access")
def scca_approve_assessment(assessment_id: int):
    assessment = _get(assessment_id)
    note = _body(DecisionIn).note
    return _outcome(approval.approve(assessment, _current_user(), note))


@api_bp.post("/scca/assessments/<int:assessment_id>/reject")
@require_permission("scca.access")
def scca_reject_assessment(assessment_id: int):
    assessment = _get(assessment_id)
    note = _body(DecisionIn).note
    return _outcome(approval.reject(assessment, _current_user(), note))


@api_bp.post("/scca/assessments/<int:assessment_id>/comments")
@require_permission("scca.access")
def scca_add_comment(assessment_id: int):
    assessment = _get(assessment_id)
    data = _body(CommentIn)
    approval.add_comment(assessment, _current_user(), _roles(), data.tab, data.body)
    return jsonify(_detail(assessment)), 201
