"""RA reference data: a configuration version (the workbook formula and texts), the building
types and divisions, a calculation preview, map settings and the team charts."""

from flask import abort, current_app, jsonify, make_response, request

from ...auth import current_permissions, require_permission
from ...extensions import db
from ...models import RaFormulaVersion
from ...models.ra import (
    GUIDE_SCALES,
    KIND_INPUTS,
    KINDS,
    LEVELS,
    RATING_TEXT_FIELDS,
)
from ...schemas.ra import RatingsIn
from ...services.ra import assessments, diagrams, divisions, texts, waqi
from ...services.ra.access import ANY_ACCESS, ANY_EDIT, LOCATION_READ
from ...services.ra.calculator import hazard_issues, hazard_warnings, rate_hazard
from ...services.ra.formula import active_version, load_config
from .. import api_bp
from .common import body, issues, kind_arg, require_version, result


def formula_payload(version) -> dict:
    """A configuration version as the assessment pages read it."""
    guides = {scale: [] for scale in GUIDE_SCALES}
    for guide in sorted(version.guides, key=lambda g: -g.rating):
        guides[guide.scale].append(
            {"rating": guide.rating, "label": guide.label, "guidance": guide.guidance}
        )
    words = texts.texts(version)
    return {
        "code": version.code,
        "kind": version.kind,
        "name": version.name,
        "renewal_months": version.renewal_months,
        "status": version.status,
        "levels": list(LEVELS),
        "inputs": list(KIND_INPUTS[version.kind]),
        # The sign-off steps in approval order (RA configuration > Sign-off steps).
        "signoff_roles": [step.code for step in texts.steps(version)],
        "signoff_steps": texts.roles(version),
        "signoff_statement_en": words["signoff_statement_en"],
        "risk_summary_note_en": words["risk_summary_note_en"],
        "building_pending_note_en": words["building_pending_note_en"],
        "mitigation_note_en": words["mitigation_note_en"],
        "how_ra_works_en": words["how_ra_works_en"],
        "hazard_intro": words["hazard_intro"],
        "type_description": words["type_description"],
        "categories": [
            {
                "code": category.code,
                "name": category.name,
                # A group has one name, shown everywhere: `label` (the former English label,
                # still read by older screens) is the name too. The column stays until a later
                # contract migration drops it.
                "label": category.name,
                "hazards": [
                    {"code": h.code, "no": h.no, "short_name": h.short_name, "name": h.name}
                    for h in category.hazards
                ],
            }
            for category in version.categories
        ],
        "guides": guides,
        "matrix": [
            {"probability": m.probability, "impact": m.impact, "level": m.level}
            for m in sorted(version.matrix, key=lambda m: (-m.probability, m.impact))
        ],
        "mitigation_examples": [
            {"area": e.area, "example": e.example} for e in version.mitigation_examples
        ],
    }


@api_bp.get("/ra/formula")
@require_permission(*LOCATION_READ)
def ra_formula():
    """The active configuration of a kind, or (`version=<code>` with its `kind`) the version an
    assessment was created on. A draft is only shown to those who read RA configuration."""
    code = request.args.get("version")
    if not code:
        return jsonify(formula_payload(require_version(kind_arg())))
    return jsonify(formula_payload(_shown_version(code)))


def _shown_version(code: str) -> RaFormulaVersion:
    """The version `code` (of `?kind=`); a draft is only shown to those who read RA
    configuration."""
    query = db.select(RaFormulaVersion).filter_by(code=code)
    if request.args.get("kind"):
        # Codes are numbered per kind: RA and RA Branch can both have V.4.
        query = query.filter_by(kind=kind_arg())
    version = db.session.scalars(query.order_by(RaFormulaVersion.kind.desc())).first()
    if version is None or (
        version.status == "draft" and "ra.config.view" not in current_permissions()
    ):
        abort(404)
    return version


@api_bp.get("/ra/building-types")
@require_permission(*LOCATION_READ)
def ra_building_types():
    """The two kinds of building, with the description RA configuration gives each."""
    items = []
    for kind in KINDS:
        version = active_version(kind)
        items.append(
            {
                "kind": kind,
                "label": "Branch" if kind == "branch" else "Head office building",
                "description": texts.text(version, "type_description") if version else None,
            }
        )
    return jsonify(items=items)


@api_bp.get("/ra/divisions")
@require_permission(*LOCATION_READ)
def ra_list_divisions():
    """The divisions a building's units are picked from: the active ones of the active version
    of `?kind=` (head_office when omitted)."""
    rows = divisions.list_divisions(kind_arg())
    return jsonify(items=[divisions.view(row) for row in rows])


@api_bp.post("/ra/divisions")
@require_permission(*ANY_EDIT)
def ra_create_division():
    """Deprecated: a division is added in a draft of RA configuration."""
    abort(409, divisions.DRAFT_ONLY)


@api_bp.post("/ra/calculate")
@require_permission(*ANY_ACCESS)
def ra_calculate():
    """Preview results for hazards without saving (the same rules as saving ratings)."""
    kind = kind_arg()
    data = body(RatingsIn)
    version = require_version(kind)
    assessments.check_ratings(data.ratings, {hazard.code for hazard in version.hazards}, kind)
    matrix = load_config(version).matrix
    results = {}
    for item in data.ratings:
        inputs = {name: assessments.to_stored(getattr(item, name)) for name in KIND_INPUTS[kind]}
        texts = {name: getattr(item, name) for name in RATING_TEXT_FIELDS}
        rated = rate_hazard(inputs, matrix, kind)
        results[item.code] = {
            "result": result(rated),
            "issues": issues(hazard_issues(inputs, texts, rated, kind)),
            "warnings": issues(hazard_warnings(rated)),
        }
    return jsonify(results=results)


@api_bp.get("/ra/map-settings")
@require_permission(*LOCATION_READ)
def ra_map_settings():
    """Where the map tiles come from (set per environment on the backend), and whether WAQI's
    air quality stations can be shown (a WAQI token is set)."""
    config = current_app.config
    return jsonify(
        tile_url=config["MAP_TILE_URL"],
        attribution=config["MAP_TILE_ATTRIBUTION"],
        max_zoom=config["MAP_MAX_ZOOM"],
        waqi_enabled=bool(waqi.token()),
    )


@api_bp.get("/ra/diagrams/<diagram>")
@require_permission(*LOCATION_READ)
def ra_diagram(diagram: str):
    """The recovery team structure (`recovery_team`) or the location call tree (`call_tree`)
    chart of a kind, as an image: the one its active version uploaded (or `version=<code>`'s, an
    assessment's or a draft's), else the workbook's."""
    code = request.args.get("version")
    version = _shown_version(code) if code else None
    kind = version.kind if version is not None else kind_arg()
    picture = diagrams.picture(kind, diagram, version)
    response = make_response(picture.data)
    response.content_type = picture.content_type
    response.headers["Content-Disposition"] = f'inline; filename="{diagram}.{picture.extension}"'
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.cache_control.private = True
    response.cache_control.no_cache = True
    response.set_etag(picture.sha256)
    return response.make_conditional(request)
