"""BIANCA Excel: download the template, read a filled one (preview), and make or replace a
draft from it. The file is checked by its content, not its name (services/bianca/imports.py)."""

import io

from flask import jsonify, request, send_file

from ...auth import current_user, require_permission
from ...errors import ValidationFailed
from ...services.bianca import config, imports, template
from .. import api_bp
from .assessments import _detail, _get


def _user_with_group():
    user = current_user()
    if not user.org_group:
        raise ValidationFailed(
            {"org_group": "Your profile has no Group, so a BIA can't be made for you."}
        )
    return user


def _upload() -> bytes:
    file = request.files.get("file")
    if file is None:
        raise ValidationFailed({"file": "Choose the workbook (.xlsx)."})
    return file.read(imports.MAX_BYTES + 1)


@api_bp.get("/bianca/imports/template")
@require_permission("bianca.create")
def bianca_import_template():
    """The empty BIA workbook for the signed-in user's Group, with the application systems and
    office locations of the database in its drop-downs."""
    user = _user_with_group()
    assessment_id = request.args.get("assessment_id", type=int)
    cfg = config.load(_get(assessment_id)) if assessment_id else config.load()
    return send_file(
        io.BytesIO(template.build_template(user, cfg)),
        mimetype=template.MIME_TYPE,
        as_attachment=True,
        download_name=template.template_filename(user),
    )


@api_bp.post("/bianca/imports/preview")
@require_permission("bianca.create")
def bianca_import_preview():
    return jsonify(imports.preview(_upload(), _user_with_group()))


@api_bp.post("/bianca/imports")
@require_permission("bianca.create")
def bianca_import_create():
    """Makes a draft from the workbook; 422 with the list of problems while anything is
    missing or wrong."""
    bia, result = imports.import_new(_upload(), _user_with_group())
    if bia is None:
        return jsonify(
            error="import_failed", message="The workbook can't be imported.", **result
        ), 422
    return jsonify(**_detail(bia), import_result=result), 201


@api_bp.post("/bianca/assessments/<int:bia_id>/import/preview")
@require_permission("bianca.access")
def bianca_import_into_preview(bia_id: int):
    bia = _get(bia_id, edit=True)
    return jsonify(imports.preview(_upload(), _user_with_group(), bia))


@api_bp.post("/bianca/assessments/<int:bia_id>/import")
@require_permission("bianca.access")
def bianca_import_into(bia_id: int):
    """Replaces an open draft's content with the workbook's."""
    bia = _get(bia_id, edit=True)
    done, result = imports.import_into(bia, _upload(), _user_with_group())
    if not done:
        return jsonify(
            error="import_failed", message="The workbook can't be imported.", **result
        ), 422
    return jsonify(**_detail(bia), import_result=result)
