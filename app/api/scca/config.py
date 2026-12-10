"""Administration > SCCA configuration (versions of the lists, questions and guides, sign-off
steps, formula and rating notes) and the live default and fixed signers, picked on the
Sign-off steps tab. The reminder rules (`/admin/settings/scca`) are its Reminders tab."""

from __future__ import annotations

import io

from flask import jsonify, request, send_file

from ...auth import current_permissions, current_user, require_permission
from ...errors import ValidationFailed
from ...extensions import db
from ...schemas.scca.config import (
    CalculateDraftIn,
    DraftCreate,
    DrIn,
    FormulaIn,
    ListIn,
    NotesIn,
    QuestionsIn,
    SignerIn,
    StepCommentsIn,
    StepsIn,
    VersionUpdate,
    WindowsIn,
)
from ...services.admin import audit
from ...services.scca import admin_config, imports
from ...services.scca import config as scca_config
from ...services.scca.calculator import missing_codes, validate_ratings
from ...services.scca.formula import load_config
from ...services.scca.reports import excel
from .. import api_bp
from .assessments import _result

BASE = "/admin/scca-config/versions"


def _body(schema):
    return schema.model_validate(request.get_json(silent=True) or {})


def _view(version) -> dict:
    permissions = current_permissions()
    user = current_user()
    draft = version.status == "draft"
    requested = version.requested_by_id is not None
    return {
        **scca_config.payload(version),
        **admin_config.meta(version),
        "problems": admin_config.problems(version) if draft else [],
        "can": {
            "edit": draft and "scca.config.manage" in permissions,
            "request_publish": draft and not requested and "scca.config.manage" in permissions,
            "withdraw_request": draft and requested and "scca.config.manage" in permissions,
            "publish": (
                draft
                and requested
                and "scca.config.publish" in permissions
                and user is not None
                and user.id != version.requested_by_id
            ),
            "discard": draft and "scca.config.manage" in permissions,
        },
    }


@api_bp.get(BASE)
@require_permission("scca.config.view")
def scca_config_versions():
    return jsonify(
        items=admin_config.versions(),
        can_start_draft=(
            "scca.config.manage" in current_permissions()
            and not any(row["status"] == "draft" for row in admin_config.versions())
        ),
    )


@api_bp.post(BASE)
@require_permission("scca.config.manage")
def scca_config_start_draft():
    data = _body(DraftCreate)
    draft = admin_config.start_draft(current_user(), data.code, data.name, data.notes)
    return jsonify(_view(draft)), 201


@api_bp.get(f"{BASE}/<code>")
@require_permission("scca.config.view")
def scca_config_version(code: str):
    return jsonify(_view(admin_config.get(code)))


@api_bp.patch(f"{BASE}/<code>")
@require_permission("scca.config.manage")
def scca_config_update_version(code: str):
    version = admin_config.update_meta(admin_config.get(code), _body(VersionUpdate), current_user())
    return jsonify(_view(version))


@api_bp.delete(f"{BASE}/<code>")
@require_permission("scca.config.manage")
def scca_config_discard(code: str):
    admin_config.discard(admin_config.get(code), current_user())
    return "", 204


@api_bp.put(f"{BASE}/<code>/lists/<name>")
@require_permission("scca.config.manage")
def scca_config_set_list(code: str, name: str):
    version = admin_config.set_list(admin_config.get(code), name, _body(ListIn), current_user())
    return jsonify(_view(version))


@api_bp.put(f"{BASE}/<code>/questions")
@require_permission("scca.config.manage")
def scca_config_set_questions(code: str):
    version = admin_config.set_questions(admin_config.get(code), _body(QuestionsIn), current_user())
    return jsonify(_view(version))


@api_bp.put(f"{BASE}/<code>/steps")
@require_permission("scca.config.manage")
def scca_config_set_steps(code: str):
    version = admin_config.set_steps(admin_config.get(code), _body(StepsIn), current_user())
    return jsonify(_view(version))


@api_bp.put(f"{BASE}/<code>/windows")
@require_permission("scca.config.manage")
def scca_config_set_windows(code: str):
    version = admin_config.set_windows(admin_config.get(code), _body(WindowsIn), current_user())
    return jsonify(_view(version))


@api_bp.put(f"{BASE}/<code>/formula")
@require_permission("scca.config.manage")
def scca_config_set_formula(code: str):
    version = admin_config.set_formula(admin_config.get(code), _body(FormulaIn), current_user())
    return jsonify(_view(version))


@api_bp.put(f"{BASE}/<code>/dr")
@require_permission("scca.config.manage")
def scca_config_set_dr(code: str):
    version = admin_config.set_dr(admin_config.get(code), _body(DrIn), current_user())
    return jsonify(_view(version))


@api_bp.put(f"{BASE}/<code>/notes")
@require_permission("scca.config.manage")
def scca_config_set_notes(code: str):
    version = admin_config.set_notes(admin_config.get(code), _body(NotesIn), current_user())
    return jsonify(_view(version))


@api_bp.post(f"{BASE}/<code>/calculate")
@require_permission("scca.config.view")
def scca_config_calculate(code: str):
    """Try the version's formula on a set of ratings (the calculator on the Formula tab)."""
    version = admin_config.get(code)
    ratings = _body(CalculateDraftIn).ratings
    config = load_config(version)
    errors = validate_ratings(config, ratings)
    if errors:
        raise ValidationFailed({f"ratings.{key}": msg for key, msg in errors.items()})
    result = admin_config.calculate_with(version, ratings)
    return jsonify(
        result={**_result(result), "category": result.category} if result else None,
        missing=missing_codes(config, ratings),
    )


@api_bp.get(f"{BASE}/<code>/impact")
@require_permission("scca.config.view")
def scca_config_impact(code: str):
    return jsonify(admin_config.impact(admin_config.get(code)))


@api_bp.get(f"{BASE}/<code>/diff")
@require_permission("scca.config.view")
def scca_config_diff(code: str):
    other = request.args.get("against")
    return jsonify(
        admin_config.diff(admin_config.get(code), admin_config.get(other) if other else None)
    )


@api_bp.get(f"{BASE}/<code>/template.xlsx")
@require_permission("scca.config.view")
def scca_config_template(code: str):
    """The Excel template of any version (draft, active or retired), built from its
    configuration. A draft's is marked DRAFT and is refused on upload."""
    version = admin_config.get(code)
    data = imports.version_template(version)
    audit.record(
        "scca.config_template_downloaded",
        current_user(),
        target=version,
        detail={"version": version.code, "status": version.status},
    )
    db.session.commit()
    return send_file(
        io.BytesIO(data),
        mimetype=excel.MIME_TYPE,
        as_attachment=True,
        download_name=imports.version_template_filename(version),
    )


@api_bp.post(f"{BASE}/<code>/request-publish")
@require_permission("scca.config.manage")
def scca_config_request_publish(code: str):
    return jsonify(_view(admin_config.request_publish(admin_config.get(code), current_user())))


@api_bp.post(f"{BASE}/<code>/withdraw-request")
@require_permission("scca.config.manage")
def scca_config_withdraw_request(code: str):
    return jsonify(_view(admin_config.withdraw_request(admin_config.get(code), current_user())))


@api_bp.post(f"{BASE}/<code>/publish")
@require_permission("scca.config.publish")
def scca_config_publish(code: str):
    return jsonify(_view(admin_config.publish(admin_config.get(code), current_user())))


# --- live default and fixed signers (SCCA configuration > Sign-off steps) ---------------------


@api_bp.get("/admin/settings/scca/signers")
@require_permission("scca.settings.manage", "scca.config.manage")
def scca_signers_get():
    return jsonify(items=admin_config.signer_steps())


@api_bp.put("/admin/settings/scca/signers/<step_code>")
@require_permission("scca.settings.manage", "scca.config.manage")
def scca_signers_put(step_code: str):
    data = _body(SignerIn)
    return jsonify(admin_config.set_signer(step_code, data.user_id, current_user()))


# --- live comments on every tab (SCCA configuration > Sign-off steps) --------------------------


@api_bp.get("/admin/settings/scca/step-comments")
@require_permission("scca.settings.manage", "scca.config.manage")
def scca_step_comments_get():
    return jsonify(items=admin_config.comment_steps())


@api_bp.put("/admin/settings/scca/step-comments/<step_code>")
@require_permission("scca.settings.manage", "scca.config.manage")
def scca_step_comments_put(step_code: str):
    data = _body(StepCommentsIn)
    return jsonify(admin_config.set_comment_step(step_code, data.comments_all_tabs, current_user()))
