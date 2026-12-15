"""Administration > RA configuration: versions per kind (hazards and guides, sign-off steps,
statements and notes, divisions, team charts and assessment windows), the live default and
fixed signers, the reminder and escalation rules, the access scope, and the live settings of
the past disasters and the emergency places (`api/ra/live_sources.py`). The Sites settings
(disaster or incident per hazard, earthquakes) are in Sites configuration
(`api/ra/sites_config.py`), which is closed to new settings."""

from __future__ import annotations

from flask import abort, jsonify, request

from ...auth import current_permissions, current_user, require_permission
from ...errors import ValidationFailed
from ...extensions import db
from ...models import RaAccessRule, RaLocation, User
from ...models.ra import KINDS, LEVELS, RENEWAL_STATUSES, SCOPED_REASONS
from ...schemas.ra import (
    AccessRuleIn,
    DivisionIn,
    DivisionUpdate,
    DraftCreate,
    GuidesIn,
    HazardsIn,
    HazardTypeIn,
    MitigationExamplesIn,
    SettingsIn,
    SignerIn,
    StepCommentsIn,
    StepsIn,
    TextsIn,
    VersionUpdate,
)
from ...schemas.ra.window import RaWindowsIn
from ...services.ra import (
    access_rules,
    admin_config,
    crisis,
    diagrams,
    divisions,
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
        **admin_config.windows_view(version),
        # What is stored (empty when the default is used) and the defaults, for the editor.
        "stored_texts": {field: getattr(version, field) for field in texts.TEXT_FIELDS},
        "default_texts": texts.DEFAULTS.get(version.kind, {}),
        "default_steps": [step.view() for step in texts.default_steps(version.kind)],
        # Disaster or incident per hazard: live, not part of the version (see set_hazard_type).
        "hazard_types": crisis.version_hazard_types(version),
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
            # The type of event of a hazard is live: changed on any version, at once.
            "set_hazard_type": MANAGE in permissions,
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


@api_bp.put(f"{BASE}/hazard-types/<code>")
@require_permission(MANAGE)
def ra_config_set_hazard_type(code: str):
    """Whether one hazard is a disaster or an incident, live: it applies at once, also to the
    active version (its data sources and the Historical card follow it). Audited."""
    data = body(HazardTypeIn)
    return jsonify(code=code, type=crisis.set_hazard_type(code, data.type, current_user()))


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


@api_bp.put(f"{BASE}/versions/<code>/windows")
@require_permission(MANAGE)
def ra_config_set_windows(code: str):
    version = admin_config.set_windows(_version(code), body(RaWindowsIn), current_user())
    return jsonify(_view(version))


# --- divisions of a version -----------------------------------------------------------------


@api_bp.get(f"{BASE}/versions/<code>/divisions")
@require_permission(VIEW)
def ra_config_version_divisions(code: str):
    return jsonify(
        items=divisions.views(_version(code)), directorates=divisions.directorate_options()
    )


@api_bp.post(f"{BASE}/versions/<code>/divisions")
@require_permission(MANAGE)
def ra_config_create_version_division(code: str):
    division = admin_config.create_division(_version(code), body(DivisionIn), current_user())
    return jsonify(divisions.view(division, 0)), 201


@api_bp.patch(f"{BASE}/versions/<code>/divisions/<int:division_id>")
@require_permission(MANAGE)
def ra_config_update_version_division(code: str, division_id: int):
    version = _version(code)
    division = admin_config.update_division(
        version, division_id, body(DivisionUpdate), current_user()
    )
    return jsonify(divisions.view(division, divisions.usage(version.kind).get(division_id, 0)))


@api_bp.delete(f"{BASE}/versions/<code>/divisions/<int:division_id>")
@require_permission(MANAGE)
def ra_config_delete_version_division(code: str, division_id: int):
    admin_config.delete_division(_version(code), division_id, current_user())
    return "", 204


# --- team charts of a version (recovery team structure and call tree) -----------------------


@api_bp.get(f"{BASE}/versions/<code>/diagrams")
@require_permission(VIEW)
def ra_config_version_diagrams(code: str):
    """Both charts of the version: uploaded or the workbook's (the image is
    /api/ra/diagrams/…?version=)."""
    version = _version(code)
    return jsonify(items=diagrams.views(version.kind, version))


@api_bp.put(f"{BASE}/versions/<code>/diagrams/<diagram>")
@require_permission(MANAGE)
def ra_config_upload_version_diagram(code: str, diagram: str):
    """Replace a chart of the draft with a PNG or JPEG (multipart field `file`, 5 MB or
    less)."""
    return jsonify(
        admin_config.upload_diagram(
            _version(code), diagram, request.files.get("file"), current_user()
        )
    )


@api_bp.delete(f"{BASE}/versions/<code>/diagrams/<diagram>")
@require_permission(MANAGE)
def ra_config_reset_version_diagram(code: str, diagram: str):
    """Go back to the workbook's picture in the draft."""
    return jsonify(admin_config.reset_diagram(_version(code), diagram, current_user()))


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


# --- live comments on every tab (Sign-off steps tab) ---------------------------------------


@api_bp.get(f"{BASE}/step-comments")
@require_permission(VIEW)
def ra_config_step_comments():
    """Every step of the active and draft versions with its live *Comments on every tab*."""
    return jsonify(items=admin_config.comment_steps(_signer_kind()))


@api_bp.put(f"{BASE}/step-comments/<step_code>")
@require_permission(MANAGE)
def ra_config_set_step_comments(step_code: str):
    data = body(StepCommentsIn)
    return jsonify(
        admin_config.set_comment_step(
            _signer_kind(), step_code, data.comments_all_tabs, current_user()
        )
    )


# --- divisions before the versions held them (deprecated) -----------------------------------


@api_bp.get(f"{BASE}/divisions")
@require_permission(VIEW)
def ra_config_divisions():
    """Deprecated, for an older frontend: RA HO's divisions in its active version."""
    used = divisions.usage("head_office")
    rows = divisions.list_divisions("head_office", active=None)
    return jsonify(items=[divisions.view(row, used.get(row.ref, 0)) for row in rows])


@api_bp.post(f"{BASE}/divisions")
@api_bp.patch(f"{BASE}/divisions/<int:division_id>")
@api_bp.delete(f"{BASE}/divisions/<int:division_id>")
@require_permission(MANAGE)
def ra_config_change_division(division_id: int | None = None):
    """Deprecated: divisions are changed in a draft version (versions/<code>/divisions)."""
    abort(409, divisions.DRAFT_ONLY)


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


# --- team charts (recovery team structure and call tree) -----------------------------------


@api_bp.get(f"{BASE}/diagrams")
@require_permission(VIEW)
def ra_config_diagrams():
    """Deprecated, for an older frontend: both charts of `?kind=`'s active version (the image
    is /api/ra/diagrams/…)."""
    return jsonify(items=diagrams.views(kind_arg()))


@api_bp.put(f"{BASE}/diagrams/<diagram>")
@api_bp.delete(f"{BASE}/diagrams/<diagram>")
@require_permission(MANAGE)
def ra_config_change_diagram(diagram: str):
    """Deprecated: charts are changed in a draft version (versions/<code>/diagrams)."""
    abort(409, divisions.DRAFT_ONLY)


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
