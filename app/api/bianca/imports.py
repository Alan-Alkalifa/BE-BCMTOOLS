"""BIANCA Excel: download the template, read a filled one (preview), and make or replace a
draft from it. The file is checked by its content, not its name (services/bianca/imports.py)."""

import io

from flask import jsonify, request, send_file

from ...auth import current_user, require_permission
from ...errors import ValidationFailed
from ...services.bianca import assessments, imports, lookups, template
from .. import api_bp
from .assessments import _detail, _get


def _user_with_group():
    user = current_user()
    if not user.org_group:
        raise ValidationFailed(
            {"org_group": "Your profile has no Group: pick one for the template."}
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
    """The empty BIA workbook for a Group (`directorate`, `sub_directorate`, `org_group`, picked
    from the organisation list; left out, the signed-in user's own Group), with the application
    systems and office locations of the database in its drop-downs."""
    args = [request.args.get(k, "").strip() or None for k in assessments.ORG_FIELDS]
    if any(args):
        if not lookups.org_exists(*args):
            raise ValidationFailed(
                {"org_group": "Pick the Directorate, Sub Directorate and Group from the list."}
            )
        org = template.OrgUnit(*args)
    else:
        org = _user_with_group()
    return send_file(
        io.BytesIO(template.build_template(org)),
        mimetype=template.MIME_TYPE,
        as_attachment=True,
        download_name=template.template_filename(org),
    )


@api_bp.post("/bianca/imports/preview")
@require_permission("bianca.create")
def bianca_import_preview():
    return jsonify(imports.preview(_upload(), current_user()))


@api_bp.post("/bianca/imports")
@require_permission("bianca.create")
def bianca_import_create():
    """Makes a draft from the workbook; 422 with the list of problems while anything is
    missing or wrong."""
    bia, result = imports.import_new(_upload(), current_user())
    if bia is None:
        return jsonify(
            error="import_failed", message="The workbook can't be imported.", **result
        ), 422
    return jsonify(**_detail(bia), import_result=result), 201


@api_bp.post("/bianca/assessments/<int:bia_id>/import/preview")
@require_permission("bianca.access")
def bianca_import_into_preview(bia_id: int):
    bia = _get(bia_id, edit=True)
    return jsonify(imports.preview(_upload(), current_user(), bia))


@api_bp.post("/bianca/assessments/<int:bia_id>/import")
@require_permission("bianca.access")
def bianca_import_into(bia_id: int):
    """Replaces an open draft's content with the workbook's."""
    bia = _get(bia_id, edit=True)
    done, result = imports.import_into(bia, _upload(), current_user())
    if not done:
        return jsonify(
            error="import_failed", message="The workbook can't be imported.", **result
        ), 422
    return jsonify(**_detail(bia), import_result=result)
