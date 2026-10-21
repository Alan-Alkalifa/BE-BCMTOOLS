"""RA reference data: the active workbook formula, a calculation preview and map settings."""

from flask import current_app, jsonify

from ...auth import require_permission
from ...models.ra import GUIDE_SCALES, KIND_INPUTS, KIND_SIGNOFF_ROLES, LEVELS, RATING_TEXT_FIELDS
from ...schemas.ra import RatingsIn
from ...services.ra import assessments
from ...services.ra.access import ACCESS
from ...services.ra.calculator import hazard_issues, hazard_warnings, rate_hazard
from ...services.ra.formula import load_config
from .. import api_bp
from .common import body, issues, kind_arg, require_version, result


@api_bp.get("/ra/formula")
@require_permission(ACCESS)
def ra_formula():
    version = require_version(kind_arg())
    guides = {scale: [] for scale in GUIDE_SCALES}
    for guide in sorted(version.guides, key=lambda g: -g.rating):
        guides[guide.scale].append(
            {"rating": guide.rating, "label": guide.label, "guidance": guide.guidance}
        )
    return jsonify(
        code=version.code,
        kind=version.kind,
        name=version.name,
        levels=list(LEVELS),
        inputs=list(KIND_INPUTS[version.kind]),
        signoff_roles=list(KIND_SIGNOFF_ROLES[version.kind]),
        instructions=(version.instructions or "").splitlines(),
        signoff_statement=version.signoff_statement,
        risk_summary_note=version.risk_summary_note,
        categories=[
            {
                "code": category.code,
                "name": category.name,
                "label": category.label,
                "hazards": [
                    {"code": h.code, "no": h.no, "short_name": h.short_name, "name": h.name}
                    for h in category.hazards
                ],
            }
            for category in version.categories
        ],
        guides=guides,
        matrix=[
            {"probability": m.probability, "impact": m.impact, "level": m.level}
            for m in sorted(version.matrix, key=lambda m: (-m.probability, m.impact))
        ],
        mitigation_examples=[
            {"area": e.area, "example": e.example} for e in version.mitigation_examples
        ],
    )


@api_bp.post("/ra/calculate")
@require_permission(ACCESS)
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
@require_permission(ACCESS)
def ra_map_settings():
    """Where the map tiles come from (set per environment on the backend)."""
    config = current_app.config
    return jsonify(
        tile_url=config["MAP_TILE_URL"],
        attribution=config["MAP_TILE_ATTRIBUTION"],
        max_zoom=config["MAP_MAX_ZOOM"],
    )
