"""BIA parameter and approval-template administration."""

import io

from flask import jsonify, request, send_file

from ...auth import current_user, require_permission
from ...extensions import db
from ...models import BiancaConfigVersion
from ...schemas.bianca.config import ConfigUpdate, RevisionIn
from ...schemas.bianca.window import BiancaWindowsIn
from ...services.bianca import config, config_export
from .. import api_bp


@api_bp.get("/admin/bianca-config/versions")
@require_permission("bianca.config.view")
def bianca_config_versions():
    rows = db.session.scalars(
        db.select(BiancaConfigVersion).order_by(BiancaConfigVersion.id.desc())
    )
    return jsonify(items=[config.view(row) for row in rows])


@api_bp.post("/admin/bianca-config/versions")
@require_permission("bianca.config.manage")
def bianca_config_start():
    return jsonify(config.view(config.start(current_user()))), 201


@api_bp.get("/admin/bianca-config/versions/<int:version_id>")
@require_permission("bianca.config.view")
def bianca_config_get(version_id):
    return jsonify(config.view(config.get(version_id)))


@api_bp.get("/admin/bianca-config/versions/<int:version_id>/personnel.xlsx")
@require_permission("bianca.config.view")
def bianca_config_personnel_export(version_id):
    row = config.get(version_id)
    return send_file(
        io.BytesIO(config_export.personnel(row)),
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        as_attachment=True,
        download_name=f"BIA_Personnel_Levels_{row.code}.xlsx",
        max_age=0,
    )


@api_bp.put("/admin/bianca-config/versions/<int:version_id>")
@require_permission("bianca.config.manage")
def bianca_config_update(version_id):
    data = ConfigUpdate.model_validate(request.get_json(silent=True) or {})
    return jsonify(config.view(config.update(version_id, data, current_user())))


@api_bp.put("/admin/bianca-config/versions/<int:version_id>/windows")
@require_permission("bianca.config.manage")
def bianca_config_set_windows(version_id):
    data = BiancaWindowsIn.model_validate(request.get_json(silent=True) or {})
    return jsonify(config.view(config.set_windows(version_id, data, current_user())))


@api_bp.put("/admin/bianca-config/versions/<int:version_id>/email-templates")
@require_permission("bianca.config.manage")
def bianca_config_set_email_templates(version_id):
    body = request.get_json(silent=True) or {}
    return jsonify(config.view(config.set_email_templates(version_id, body, current_user())))


@api_bp.post("/admin/bianca-config/versions/<int:version_id>/request-publish")
@require_permission("bianca.config.manage")
def bianca_config_request(version_id):
    return _action(version_id, "request")


@api_bp.post("/admin/bianca-config/versions/<int:version_id>/withdraw")
@require_permission("bianca.config.manage")
def bianca_config_withdraw(version_id):
    return _action(version_id, "withdraw")


@api_bp.post("/admin/bianca-config/versions/<int:version_id>/publish")
@require_permission("bianca.config.publish")
def bianca_config_publish(version_id):
    return _action(version_id, "publish")


@api_bp.delete("/admin/bianca-config/versions/<int:version_id>")
@require_permission("bianca.config.manage")
def bianca_config_discard(version_id):
    return _action(version_id, "discard")


def _action(version_id, operation):
    data = RevisionIn.model_validate(request.get_json(silent=True) or {})
    row = config.action(version_id, data.revision, operation, current_user())
    return jsonify(config.view(row)) if row else ("", 204)
