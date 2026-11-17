"""Administration > RA configuration: versions per kind (hazards and guides, sign-off steps,
statements and notes), the live default and fixed signers, the division list, the reminder
and escalation rules and the team charts."""

from __future__ import annotations

from flask import jsonify, request

from ...auth import current_permissions, current_user, require_permission
from ...errors import ValidationFailed
from ...extensions import db
from ...models import RaAccessRule, RaLocation, User
from ...models.ra import KINDS, LEVELS, RENEWAL_STATUSES, SCOPED_REASONS
from ...schemas.ra import (
    AccessRuleIn,
    AirQualitySettingsIn,
    BmkgSettingsIn,
    DibiSettingsIn,
    DivisionIn,
    DivisionUpdate,
    DraftCreate,
    GuidesIn,
    HazardsIn,
    HazardTypesIn,
    MitigationExamplesIn,
    OutbreakSettingsIn,
    SettingsIn,
    SignerIn,
    StepsIn,
    TextsIn,
    VersionUpdate,
)
from ...services.ra import (
    access_rules,
    admin_config,
    air_quality,
    bmkg,
    crisis,
    diagrams,
    dibi,
    divisions,
    outbreaks,
    scope,
    texts,
)
from .. import api_bp
from .common import body, kind_arg
from .config import formula_payload

BASE = "/admin/ra-config"
KIND_LABELS = {"head_office": "Head office buildings", "branch": "Branches"}
VIEW, MANAGE, PUBLISH = "ra.config.view", "ra.config.manage", "ra.config.publish"


def _view(version) -> dict:
    permissions = current_permissions()
    user = current_user()
    draft = version.status == "draft"
    requested = version.requested_by_id is not None
    return {
        **formula_payload(version),
        **admin_config.meta(version),
        # What is stored (empty when the default is used) and the defaults, for the editor.
        "stored_texts": {field: getattr(version, field) for field in texts.TEXT_FIELDS},
        "default_texts": texts.DEFAULTS.get(version.kind, {}),
        "default_steps": [step.view() for step in texts.default_steps(version.kind)],
        "problems": admin_config.problems(version) if draft else [],
        "can": {
            "edit": draft and MANAGE in permissions,
            "request_publish": draft and not requested and MANAGE in permissions,
            "withdraw_request": draft and requested and MANAGE in permissions,
            "publish": (
                draft
                and requested
                and PUBLISH in permissions
                and user is not None
                and user.id != version.requested_by_id
            ),
            "discard": draft and MANAGE in permissions,
        },
    }


def _version(code: str):
    """The version `code` of `?kind=` (codes are numbered per kind)."""
    return admin_config.get(code, request.args.get("kind") or None)


@api_bp.get(f"{BASE}/versions")
@require_permission(VIEW)
def ra_config_versions():
    kind = request.args.get("kind") or None
    items = admin_config.versions(kind)
    manage = MANAGE in current_permissions()
    return jsonify(
        items=items,
        can_start_draft={
            k: manage and not any(row["status"] == "draft" and row["kind"] == k for row in items)
            for k in ("head_office", "branch")
        },
    )


@api_bp.post(f"{BASE}/versions")
@require_permission(MANAGE)
def ra_config_start_draft():
    data = body(DraftCreate)
    draft = admin_config.start_draft(data.kind, current_user(), data.code, data.name, data.notes)
    return jsonify(_view(draft)), 201


@api_bp.get(f"{BASE}/versions/<code>")
@require_permission(VIEW)
def ra_config_version(code: str):
    return jsonify(_view(_version(code)))


@api_bp.patch(f"{BASE}/versions/<code>")
@require_permission(MANAGE)
def ra_config_update_version(code: str):
    version = admin_config.update_meta(_version(code), body(VersionUpdate), current_user())
    return jsonify(_view(version))


@api_bp.delete(f"{BASE}/versions/<code>")
@require_permission(MANAGE)
def ra_config_discard(code: str):
    admin_config.discard(_version(code), current_user())
    return "", 204


@api_bp.put(f"{BASE}/versions/<code>/hazards")
@require_permission(MANAGE)
def ra_config_set_hazards(code: str):
    version = admin_config.set_hazards(_version(code), body(HazardsIn), current_user())
    return jsonify(_view(version))


@api_bp.put(f"{BASE}/versions/<code>/guides")
@require_permission(MANAGE)
def ra_config_set_guides(code: str):
    version = admin_config.set_guides(_version(code), body(GuidesIn), current_user())
    return jsonify(_view(version))


@api_bp.put(f"{BASE}/versions/<code>/mitigation-examples")
@require_permission(MANAGE)
def ra_config_set_mitigation_examples(code: str):
    version = admin_config.set_mitigation_examples(
        _version(code), body(MitigationExamplesIn), current_user()
    )
    return jsonify(_view(version))


@api_bp.put(f"{BASE}/versions/<code>/steps")
@require_permission(MANAGE)
def ra_config_set_steps(code: str):
    version = admin_config.set_steps(_version(code), body(StepsIn), current_user())
    return jsonify(_view(version))


@api_bp.put(f"{BASE}/versions/<code>/texts")
@require_permission(MANAGE)
def ra_config_set_texts(code: str):
    version = admin_config.set_texts(_version(code), body(TextsIn), current_user())
    return jsonify(_view(version))


@api_bp.get(f"{BASE}/versions/<code>/diff")
@require_permission(VIEW)
def ra_config_diff(code: str):
    other = request.args.get("against")
    return jsonify(admin_config.diff(_version(code), _version(other) if other else None))


@api_bp.post(f"{BASE}/versions/<code>/request-publish")
@require_permission(MANAGE)
def ra_config_request_publish(code: str):
    return jsonify(_view(admin_config.request_publish(_version(code), current_user())))


@api_bp.post(f"{BASE}/versions/<code>/withdraw-request")
@require_permission(MANAGE)
def ra_config_withdraw_request(code: str):
    return jsonify(_view(admin_config.withdraw_request(_version(code), current_user())))


@api_bp.post(f"{BASE}/versions/<code>/publish")
@require_permission(PUBLISH)
def ra_config_publish(code: str):
    return jsonify(_view(admin_config.publish(_version(code), current_user())))


# --- live default and fixed signers (Sign-off steps tab) -----------------------------------


def _signer_kind() -> str:
    kind = request.args.get("kind") or "head_office"
    if kind not in ("head_office", "branch"):
        raise ValidationFailed({"kind": "Use head_office or branch."})
    return kind


@api_bp.get(f"{BASE}/signers")
@require_permission(VIEW)
def ra_config_signers():
    return jsonify(items=admin_config.signer_steps(_signer_kind()))


@api_bp.put(f"{BASE}/signers/<step_code>")
@require_permission(MANAGE)
def ra_config_set_signer(step_code: str):
    data = body(SignerIn)
    return jsonify(admin_config.set_signer(_signer_kind(), step_code, data.user_id, current_user()))


# --- divisions ------------------------------------------------------------------------------


@api_bp.get(f"{BASE}/divisions")
@require_permission(VIEW)
def ra_config_divisions():
    used = divisions.usage()
    rows = divisions.list_divisions(active=None)
    return jsonify(items=[divisions.view(row, used.get(row.id, 0)) for row in rows])


@api_bp.post(f"{BASE}/divisions")
@require_permission(MANAGE)
def ra_config_create_division():
    division = divisions.create(body(DivisionIn), current_user())
    return jsonify(divisions.view(division, 0)), 201


@api_bp.patch(f"{BASE}/divisions/<int:division_id>")
@require_permission(MANAGE)
def ra_config_update_division(division_id: int):
    division = divisions.update(divisions.get(division_id), body(DivisionUpdate), current_user())
    return jsonify(divisions.view(division, divisions.usage().get(division.id, 0)))


@api_bp.delete(f"{BASE}/divisions/<int:division_id>")
@require_permission(MANAGE)
def ra_config_delete_division(division_id: int):
    divisions.delete(divisions.get(division_id), current_user())
    return "", 204


# --- reminder and escalation rules ----------------------------------------------------------


@api_bp.get(f"{BASE}/settings")
@require_permission(VIEW)
def ra_config_settings():
    row = admin_config.settings()
    return jsonify(admin_config.settings_view(row))


@api_bp.put(f"{BASE}/settings")
@require_permission(MANAGE)
def ra_config_set_settings():
    row = admin_config.set_settings(body(SettingsIn), current_user())
    return jsonify(admin_config.settings_view(row))


# --- BMKG earthquakes -------------------------------------------------------------------------


@api_bp.get(f"{BASE}/bmkg")
@require_permission(VIEW)
def ra_config_bmkg():
    """Earthquakes from BMKG: on or off, the minimum magnitude, the alert radius, the last poll."""
    return jsonify(bmkg.status_view(admin_config.settings()))


@api_bp.put(f"{BASE}/bmkg")
@require_permission(MANAGE)
def ra_config_set_bmkg():
    row = bmkg.set_settings(body(BmkgSettingsIn), current_user())
    return jsonify(bmkg.status_view(row))


# --- past disasters (BNPB's DIBI) -------------------------------------------------------------


@api_bp.get(f"{BASE}/dibi")
@require_permission(VIEW)
def ra_config_dibi():
    """Past disasters from DIBI: on or off, how often, the window, the last read, the rows and
    the RA hazard of each DIBI category."""
    return jsonify(dibi.status_view())


@api_bp.put(f"{BASE}/dibi")
@require_permission(MANAGE)
def ra_config_set_dibi():
    known = set(crisis.hazards())
    return jsonify(dibi.set_settings(body(DibiSettingsIn), current_user(), known))


@api_bp.post(f"{BASE}/dibi/import")
@require_permission(MANAGE)
def ra_config_import_dibi():
    """Keep the records of a DIBI download (Excel or CSV, as dibi.bnpb.go.id's Tabular tab
    downloads it), for when the server can't read DIBI itself."""
    upload = request.files.get("file")
    if upload is None or not upload.filename:
        raise ValidationFailed({"file": "Choose DIBI's download (Excel or CSV)."})
    records = dibi.read_file(upload.filename, upload.read())
    result = dibi.import_records(records, current_user())
    return jsonify({**result, "status": dibi.status_view()})


@api_bp.post(f"{BASE}/dibi/read")
@require_permission(MANAGE)
def ra_config_read_dibi():
    """Read DIBI at the scheduler's next run (within 30 minutes), whatever the interval."""
    row = admin_config.settings()
    row.dibi_synced_at = row.dibi_tried_at = None
    db.session.commit()
    return jsonify(dibi.status_view(row))


@api_bp.get(f"{BASE}/outbreaks")
@require_permission(VIEW)
def ra_config_outbreaks():
    """WHO's outbreak news: on or off, the hazard it counts for, the last read and the items."""
    return jsonify(outbreaks.status_view())


@api_bp.put(f"{BASE}/outbreaks")
@require_permission(MANAGE)
def ra_config_set_outbreaks():
    known = set(crisis.hazards())
    return jsonify(outbreaks.set_settings(body(OutbreakSettingsIn), current_user(), known))


@api_bp.post(f"{BASE}/outbreaks/read")
@require_permission(MANAGE)
def ra_config_read_outbreaks():
    """Read WHO's outbreak news now (a few seconds). A failure shows in the answer's error."""
    try:
        outbreaks.sync()
    except Exception:  # noqa: BLE001, S110 (kept in who_error, shown by the status)
        pass
    return jsonify(outbreaks.status_view())


@api_bp.get(f"{BASE}/air-quality")
@require_permission(VIEW)
def ra_config_air_quality():
    """OpenAQ: on or off, whether a key is set, the hazard, the threshold, the buildings read."""
    return jsonify(air_quality.status_view())


@api_bp.put(f"{BASE}/air-quality")
@require_permission(MANAGE)
def ra_config_set_air_quality():
    known = set(crisis.hazards())
    return jsonify(air_quality.set_settings(body(AirQualitySettingsIn), current_user(), known))


@api_bp.post(f"{BASE}/air-quality/read")
@require_permission(MANAGE)
def ra_config_read_air_quality():
    """Read every building again over the scheduler's next runs (PER_RUN buildings a run)."""
    return jsonify(air_quality.read_again())


# --- disaster or incident per hazard -----------------------------------------------------------


@api_bp.put(f"{BASE}/hazard-types")
@require_permission(MANAGE)
def ra_config_set_hazard_types():
    """Whether each hazard sent is a disaster or an incident: its crises then show in that menu.
    Read with GET /api/ra/hazard-types."""
    return jsonify(types=crisis.set_hazard_types(body(HazardTypesIn), current_user()))


# --- team charts (recovery team structure and call tree) -----------------------------------


@api_bp.get(f"{BASE}/diagrams")
@require_permission(VIEW)
def ra_config_diagrams():
    """Both charts of `?kind=`: uploaded or the workbook's (the image is /api/ra/diagrams/…)."""
    return jsonify(items=diagrams.views(kind_arg()))


@api_bp.put(f"{BASE}/diagrams/<diagram>")
@require_permission(MANAGE)
def ra_config_upload_diagram(diagram: str):
    """Replace a chart of `?kind=` with a PNG or JPEG (multipart field `file`, 5 MB or less)."""
    return jsonify(diagrams.upload(kind_arg(), diagram, request.files.get("file"), current_user()))


@api_bp.delete(f"{BASE}/diagrams/<diagram>")
@require_permission(MANAGE)
def ra_config_reset_diagram(diagram: str):
    """Go back to the workbook's picture."""
    return jsonify(diagrams.reset(kind_arg(), diagram, current_user()))


# --- Access scope ---------------------------------------------------------------------------


def _rule_values() -> dict:
    return AccessRuleIn.model_validate(request.get_json(silent=True) or {}).model_dump()


@api_bp.get(f"{BASE}/access-rules")
@require_permission(VIEW, MANAGE)
def ra_access_rules_list():
    def distinct(column):
        return sorted(
            value
            for value in db.session.scalars(db.select(column).where(column.is_not(None)).distinct())
            if value
        )

    return jsonify(
        items=[access_rules.view(rule) for rule in access_rules.all_rules()],
        options={
            "levels": sorted(set(distinct(User.org_level)) | {"D-1", "D-2", "D-3"}),
            "directorates": sorted(
                set(distinct(User.directorate)) | set(distinct(RaLocation.directorate))
            ),
            "kinds": [{"code": code, "label": KIND_LABELS[code]} for code in KINDS],
            "reasons": [
                {"code": code, "label": scope.REASON_LABELS[code]} for code in SCOPED_REASONS
            ],
            "renewal_statuses": [
                {"code": code, "label": scope.STATUS_LABELS[code]} for code in RENEWAL_STATUSES
            ],
            "risk_levels": [{"code": code, "label": code} for code in LEVELS],
        },
    )


@api_bp.post(f"{BASE}/access-rules")
@require_permission(MANAGE)
def ra_access_rule_create():
    rule = access_rules.create(_rule_values(), current_user())
    return jsonify(access_rules.view(rule)), 201


@api_bp.put(f"{BASE}/access-rules/<int:rule_id>")
@require_permission(MANAGE)
def ra_access_rule_update(rule_id: int):
    rule = db.get_or_404(RaAccessRule, rule_id)
    return jsonify(access_rules.view(access_rules.update(rule, _rule_values(), current_user())))


@api_bp.delete(f"{BASE}/access-rules/<int:rule_id>")
@require_permission(MANAGE)
def ra_access_rule_delete(rule_id: int):
    access_rules.delete(db.get_or_404(RaAccessRule, rule_id), current_user())
    return "", 204


@api_bp.get(f"{BASE}/access-rules/check")
@require_permission(VIEW, MANAGE)
def ra_access_rule_check():
    user = db.get_or_404(User, request.args.get("user_id", type=int) or 0)
    return jsonify(scope.check_user(user))
