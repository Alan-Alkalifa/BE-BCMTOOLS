"""BIANCA Manage: the list, and create / read / edit / delete of a BIA draft, plus the
masters the form picks from (application systems and office locations, from the database)."""

from flask import abort, jsonify, request
from werkzeug.exceptions import Conflict

from ...auth import current_permissions, current_user, require_permission
from ...extensions import db
from ...models import BiancaAssessment
from ...models.bianca import constants as c
from ...schemas.bianca.assessment import AssessmentIn
from ...services.bianca import assessments, lookups, submit
from ...services.bianca import calculator as calc
from ...services.bianca import mtd as mtd_master
from ...services.bianca.mtd import mtd_dict
from .. import api_bp


def _body():
    return AssessmentIn.model_validate(request.get_json(silent=True) or {})


def _get(bia_id: int, edit: bool = False) -> BiancaAssessment:
    bia = db.session.get(BiancaAssessment, bia_id)
    if bia is None or not assessments.can_view(bia, current_user(), current_permissions()):
        abort(404)
    if edit:
        if not assessments.can_edit(bia, current_user()):
            if assessments.is_owner(bia, current_user()) and bia.status != "draft":
                raise Conflict("Only a draft can be changed.")
            abort(403)
    return bia


def _detail(bia: BiancaAssessment) -> dict:
    return assessments.detail(bia, current_user(), current_permissions())


@api_bp.get("/bianca/assessments")
@require_permission("bianca.access")
def bianca_list_assessments():
    query = assessments.visible_to(
        db.select(BiancaAssessment), current_user(), current_permissions()
    )
    status = request.args.get("status")
    if status in c.STATUSES:
        query = query.where(BiancaAssessment.status == status)
    if request.args.get("mine") in {"1", "true"}:
        query = query.where(BiancaAssessment.created_by_id == current_user().id)
    if q := request.args.get("q", "").strip():
        term = f"%{q}%"
        query = query.where(
            BiancaAssessment.ref_no.ilike(term)
            | BiancaAssessment.org_group.ilike(term)
            | BiancaAssessment.sub_directorate.ilike(term)
            | BiancaAssessment.directorate.ilike(term)
        )
    page = db.paginate(
        query.order_by(BiancaAssessment.updated_at.desc(), BiancaAssessment.id.desc()),
        page=request.args.get("page", 1, type=int),
        per_page=min(request.args.get("per_page", 20, type=int), 100),
        error_out=False,
    )
    return jsonify(
        items=[assessments.summary(row) for row in page.items],
        page=page.page,
        per_page=page.per_page,
        total=page.total,
        pages=page.pages,
    )


@api_bp.post("/bianca/assessments")
@require_permission("bianca.create")
def bianca_create_assessment():
    bia = assessments.create(_body(), current_user())
    db.session.commit()
    return jsonify(_detail(bia)), 201


@api_bp.get("/bianca/assessments/<int:bia_id>")
@require_permission("bianca.access")
def bianca_get_assessment(bia_id: int):
    return jsonify(_detail(_get(bia_id)))


@api_bp.put("/bianca/assessments/<int:bia_id>")
@require_permission("bianca.access")
def bianca_update_assessment(bia_id: int):
    bia = _get(bia_id, edit=True)
    assessments.update(bia, _body(), current_user())
    db.session.commit()
    return jsonify(_detail(bia))


@api_bp.delete("/bianca/assessments/<int:bia_id>")
@require_permission("bianca.access")
def bianca_delete_assessment(bia_id: int):
    bia = _get(bia_id, edit=True)
    assessments.delete(bia)
    db.session.commit()
    return "", 204


@api_bp.post("/bianca/assessments/<int:bia_id>/submit")
@require_permission("bianca.access")
def bianca_submit_assessment(bia_id: int):
    """Sends a complete draft to approval (422 while anything required is empty)."""
    bia = _get(bia_id)
    submit.submit(bia, current_user())
    db.session.commit()
    return jsonify(_detail(bia))


@api_bp.post("/bianca/calculate")
@require_permission("bianca.access")
def bianca_calculate():
    """What the workbook works out from what is typed so far, without saving: the form shows it
    live (category, DAAT with its warnings, total staff, loss totals)."""
    data = _body()
    out_functions = []
    for fn in data.functions or []:
        rows = []
        for row in fn.it_dependencies:
            app = lookups.application_by_id(row.application_id)
            rto = app.rto_hours if app else row.rto
            result = calc.daat(fn.expected_mtd, rto, row.backlog_hours)
            rows.append(
                {
                    "daat_hours": result.hours,
                    "warnings": result.warnings,
                    "rto_reaches_mtd": calc.rto_reaches_mtd(fn.expected_mtd, rto),
                    "gaps_required": calc.workaround_gap_required(
                        fn.expected_mtd, rto, row.workaround, row.system_usage
                    ),
                }
            )
        out_functions.append(
            {
                "category": calc.category_for(fn.expected_mtd),
                "within_suggested_mtd": calc.mtd_within_suggested(
                    fn.expected_mtd, fn.suggested_mtd
                ),
                "it_dependencies": rows,
            }
        )
    totals = calc.loss_totals([fn.loss or [] for fn in data.functions or []])
    return jsonify(
        functions=out_functions,
        total_staff=calc.total_staff({name: getattr(data, name) for name in c.STAFF_GRADES}),
        loss_totals=totals,
        loss_alerts=[calc.loss_alert(v) for v in totals],
    )


@api_bp.get("/bianca/lookups")
@require_permission("bianca.access")
def bianca_lookups():
    """The drop-down lists of the form: the workbook's fixed lists and the MTD master.
    Application systems and locations are separate endpoints (searched as you type)."""
    return jsonify(
        periods=c.PERIODS,
        suggested_mtd=c.SUGGESTED_MTD,
        # From the MTD master (Administration > Master data > Master MTD).
        expected_mtd=[
            {"value": row.name, "category": row.category, "hours": mtd_dict(row)["hours"]}
            for row in mtd_master.options("it")
        ],
        dependency_mtd=mtd_master.names("non_it"),
        percentages=c.PERCENTAGES,
        upstream_capacity=c.UPSTREAM_CAPACITY,
        yes_no=c.YES_NO,
        system_usage=c.SYSTEM_USAGE,
        alt_site_strategies=c.ALT_SITE_STRATEGIES,
        frequencies=c.FREQUENCIES,
        staff_grades=c.STAFF_GRADES,
        scores=c.SCORES,
        max_functions=c.MAX_FUNCTIONS,
        it_slots=c.IT_SLOTS,
        dependency_slots=c.DEPENDENCY_SLOTS,
        loss_alert_idr=c.LOSS_ALERT_IDR,
        signoff_roles=[{"code": r, "title": c.ROLE_TITLES[r]} for r in c.SIGNOFF_ROLES],
        statuses=c.STATUSES,
        organisation={
            "directorate": current_user().directorate,
            "sub_directorate": current_user().sub_directorate,
            "org_group": current_user().org_group,
        },
    )


@api_bp.get("/bianca/applications")
@require_permission("bianca.access")
def bianca_applications():
    rows = lookups.applications(request.args.get("q"))
    return jsonify(items=[lookups.application_dict(row) for row in rows])


@api_bp.get("/bianca/locations")
@require_permission("bianca.access")
def bianca_locations():
    rows = lookups.locations(request.args.get("q"))
    return jsonify(items=[lookups.location_dict(row) for row in rows])


@api_bp.get("/bianca/org-options")
@require_permission("bianca.access")
def bianca_org_options():
    """The organisation from the database as cascading lists: all directorates, the sub
    directorates of `directorate` and the groups of `directorate` + `sub_directorate`."""
    return jsonify(
        lookups.org_options(
            request.args.get("directorate", "").strip() or None,
            request.args.get("sub_directorate", "").strip() or None,
        )
    )


@api_bp.get("/bianca/main-location")
@require_permission("bianca.access")
def bianca_main_location():
    """Where a Group works, from the database (the form fills Main location with it):
    `location` null when nothing is known."""
    found = lookups.main_location(
        *(request.args.get(k, "").strip() or None for k in assessments.ORG_FIELDS)
    )
    if found is None:
        return jsonify(location=None, floor=None, source=None)
    row, floor, source = found
    return jsonify(location=lookups.location_dict(row), floor=floor, source=source)


@api_bp.get("/bianca/people")
@require_permission("bianca.access")
def bianca_people():
    """Users to pick as BCM Coordinator or Alternate, with what the form fills from them
    (name, NIK, phone, email). The people of `org_group` come first."""
    rows = lookups.people(request.args.get("q"), request.args.get("org_group") or None)
    return jsonify(items=[lookups.person_dict(row) for row in rows])
