from datetime import date, datetime
from decimal import Decimal
from io import BytesIO

from flask import abort, jsonify, request, send_file, session

from ..auth import login_required
from ..errors import ValidationFailed
from ..extensions import db
from ..models import SccaAssessment, SccaFormulaVersion, User
from ..models.scca import CATEGORIES
from ..schemas.scca import (
    AnswersIn,
    AssessmentCreate,
    AssessmentUpdate,
    CalculateIn,
    InterdependenciesIn,
)
from ..services import users
from ..services.scca import assessments, reports
from ..services.scca.calculator import Result, calculate, missing_codes, validate_ratings
from ..services.scca.formula import active_version, load_config
from . import api_bp

HEADER_FIELDS = (
    "ref_no",
    "application_code",
    "application_name",
    "application_description",
    "assessment_reason",
    "application_owner",
    "it_support",
    "business_stakeholders",
    "assessor",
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
    "system_name",
    "criticality_category",
    "rto",
    "rpo",
    "dr_capacity",
    "processing_mode",
    "dependency",
    "workaround",
    "gaps",
)
SIGNOFF_FIELDS = ("role", "name", "designation", "sub_dir")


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


def _current_user() -> User | None:
    return users.get_by_oid(session["user"]["id"])


def _get(assessment_id: int) -> SccaAssessment:
    return db.get_or_404(SccaAssessment, assessment_id)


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


def _summary(assessment: SccaAssessment) -> dict:
    return {
        "id": assessment.id,
        "ref_no": assessment.ref_no,
        "application_code": assessment.application_code,
        "application_name": assessment.application_name,
        "assessment_reason": assessment.assessment_reason,
        "application_owner": assessment.application_owner,
        "assessment_date": _json(assessment.assessment_date),
        "due_date": _json(assessment.due_date),
        "computed_category": assessment.computed_category,
        "final_category": assessment.final_category,
        "is_complete": assessment.calculated_at is not None,
        "created_by": assessment.created_by.display_name if assessment.created_by else None,
        "updated_at": _json(assessment.updated_at),
    }


def _detail(assessment: SccaAssessment) -> dict:
    answers = sorted(assessment.answers, key=lambda row: row.question.sort_order)
    user = session["user"]
    return {
        "id": assessment.id,
        "can_delete": assessments.can_delete(assessment, user["id"], user["roles"]),
        "formula_version": assessment.formula_version.code,
        **_pick(assessment, HEADER_FIELDS),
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
            _pick(row, INTERDEPENDENCY_FIELDS) for row in assessment.interdependencies
        ],
        "recovery_values": [_pick(row, RECOVERY_FIELDS) for row in assessment.recovery_values],
        "signoffs": [_pick(row, SIGNOFF_FIELDS) for row in assessment.signoffs],
        "created_by": assessment.created_by.display_name if assessment.created_by else None,
        "updated_by": assessment.updated_by.display_name if assessment.updated_by else None,
        "created_at": _json(assessment.created_at),
        "updated_at": _json(assessment.updated_at),
    }


@api_bp.get("/scca/formula")
@login_required
def scca_formula():
    version = _active_version()
    return jsonify(
        code=version.code,
        name=version.name,
        categories=list(CATEGORIES),
        questions=[
            {
                "code": q.code,
                "dimension": q.dimension,
                "component": q.component,
                "label": q.label,
                "question": q.question,
                "options": [
                    {"rating": o.rating, "label": o.label, "guidance": o.guidance}
                    for o in q.options
                ],
            }
            for q in version.questions
        ],
        thresholds=[
            {"kind": t.kind, "level": t.level, "min_score": _json(t.min_score)}
            for t in sorted(version.thresholds, key=lambda t: (t.kind, -t.level))
        ],
        matrix=[
            {"cia_level": m.cia_level, "poloss_level": m.poloss_level, "category": m.category}
            for m in sorted(version.matrix, key=lambda m: (-m.poloss_level, m.cia_level))
        ],
    )


@api_bp.get("/scca/recovery-standards")
@login_required
def scca_recovery_standards():
    version = _active_version()
    return jsonify(
        items=[
            {"category": s.category, "mtd": s.mtd, "rto": s.rto, "uptime": s.uptime}
            for s in version.recovery_standards
        ]
    )


@api_bp.post("/scca/calculate")
@login_required
def scca_calculate():
    ratings = _body(CalculateIn).ratings
    config = load_config(_active_version())
    errors = validate_ratings(config, ratings)
    if errors:
        raise ValidationFailed({f"ratings.{code}": msg for code, msg in errors.items()})
    result = calculate(config, ratings)
    return jsonify(
        result={**_result(result), "category": result.category} if result else None,
        missing=missing_codes(config, ratings),
    )


@api_bp.get("/scca/assessments")
@login_required
def scca_list_assessments():
    page = assessments.list_assessments(
        q=request.args.get("q", "").strip() or None,
        category=request.args.get("category") or None,
        page=request.args.get("page", 1, type=int),
        per_page=request.args.get("per_page", 20, type=int),
    )
    return jsonify(
        items=[_summary(a) for a in page.items],
        page=page.page,
        per_page=page.per_page,
        total=page.total,
        pages=page.pages,
    )


@api_bp.post("/scca/assessments")
@login_required
def scca_create_assessment():
    data = _body(AssessmentCreate)
    assessment = assessments.create(data, _active_version(), _current_user())
    return jsonify(_detail(assessment)), 201


@api_bp.get("/scca/assessments/<int:assessment_id>")
@login_required
def scca_get_assessment(assessment_id: int):
    return jsonify(_detail(_get(assessment_id)))


@api_bp.put("/scca/assessments/<int:assessment_id>")
@login_required
def scca_update_assessment(assessment_id: int):
    assessment = _get(assessment_id)
    data = _body(AssessmentUpdate)
    return jsonify(_detail(assessments.update(assessment, data, _current_user())))


@api_bp.put("/scca/assessments/<int:assessment_id>/answers")
@login_required
def scca_set_answers(assessment_id: int):
    assessment = _get(assessment_id)
    data = _body(AnswersIn)
    return jsonify(_detail(assessments.set_answers(assessment, data.answers, _current_user())))


@api_bp.put("/scca/assessments/<int:assessment_id>/interdependencies")
@login_required
def scca_set_interdependencies(assessment_id: int):
    assessment = _get(assessment_id)
    data = _body(InterdependenciesIn)
    updated = assessments.set_interdependencies(assessment, data.interdependencies, _current_user())
    return jsonify(_detail(updated))


REPORT_FORMATS = {
    "xlsx": (reports.build_excel, reports.excel.MIME_TYPE),
    "pdf": (reports.build_pdf, reports.pdf.MIME_TYPE),
}


@api_bp.get("/scca/assessments/<int:assessment_id>/report.<fmt>")
@login_required
def scca_download_report(assessment_id: int, fmt: str):
    """The assessment as the filled SCCA Tools workbook (.xlsx) or as a PDF."""
    if fmt not in REPORT_FORMATS:
        abort(404)
    assessment = _get(assessment_id)
    build, mimetype = REPORT_FORMATS[fmt]
    filename = reports.report_filename(reports.build_report_data(assessment), fmt)
    return send_file(
        BytesIO(build(assessment)),
        mimetype=mimetype,
        as_attachment=True,
        download_name=filename,
        max_age=0,
    )


@api_bp.delete("/scca/assessments/<int:assessment_id>")
@login_required
def scca_delete_assessment(assessment_id: int):
    assessment = _get(assessment_id)
    user = session["user"]
    if not assessments.can_delete(assessment, user["id"], user["roles"]):
        abort(403)
    assessments.delete(assessment)
    return "", 204
