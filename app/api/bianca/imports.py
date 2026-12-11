"""BIANCA Excel: download the template, read a filled one (preview), and make or replace a
draft from it. The file is checked by its content, not its name (services/bianca/imports.py)."""

import io
import json

from flask import jsonify, request, send_file

from ...auth import current_user, require_permission
from ...errors import ValidationFailed
from ...extensions import db
from ...services.bianca import activity, assessments, config, imports, lookups, template
from .. import api_bp
from .assessments import _detail, _get


def _user_with_group():
    user = current_user()
    if not user.org_group:
        raise ValidationFailed(
            {"org_group": "Your profile has no Group: pick one for the template."}
        )
    return user


def _use_master() -> dict[int, int]:
    """The form field `use_master`: {function number: master row} (JSON), the functions of the
    file that take a Master business function's content instead of the file's."""
    raw = request.form.get("use_master")
    if not raw:
        return {}
    try:
        return {int(seq): int(master_id) for seq, master_id in json.loads(raw).items()}
    except (ValueError, TypeError, AttributeError) as error:
        raise ValidationFailed(
            {"use_master": "Use master must map a function number to a master business function."}
        ) from error


def _upload() -> tuple[str | None, bytes]:
    file = request.files.get("file")
    if file is None:
        raise ValidationFailed({"file": "Choose the workbook (.xlsx)."})
    return file.filename or None, file.read(imports.MAX_BYTES + 1)


def _failure_reason(result: dict) -> str:
    for item in result.get("problems") or []:
        if item.get("level") == "error" and item.get("message"):
            return str(item["message"])
    return "The workbook can't be imported."


@api_bp.get("/bianca/imports/template")
@require_permission("bianca.create")
def bianca_import_template():
    """The empty BIA workbook for a Group (`directorate`, `sub_directorate`, `org_group`, picked
    from the organisation list; with `assessment_id`, that BIA's Group; left out, the signed-in
    user's own Group), with the database's application systems and office locations and the
    lists of the BIA configuration (the BIA's own version, or the active one) in its drop-downs."""
    assessment_id = request.args.get("assessment_id", type=int)
    bia = _get(assessment_id) if assessment_id else None
    args = [request.args.get(k, "").strip() or None for k in assessments.ORG_FIELDS]
    if any(args):
        if not lookups.org_exists(*args):
            raise ValidationFailed(
                {"org_group": "Pick the Directorate, Sub Directorate and Group from the list."}
            )
        if (problem := assessments.own_group_problem(args, current_user())) is not None:
            raise ValidationFailed({"org_group": problem})
        org = template.OrgUnit(*args)
    elif bia is not None:
        org = bia
    else:
        org = _user_with_group()
    cfg = config.load(bia) if bia is not None else config.load()
    return send_file(
        io.BytesIO(template.build_template(org, cfg)),
        mimetype=template.MIME_TYPE,
        as_attachment=True,
        download_name=template.template_filename(org),
    )


@api_bp.post("/bianca/imports/preview")
@require_permission("bianca.create")
def bianca_import_preview():
    _, data = _upload()
    return jsonify(imports.preview(data, current_user()))


@api_bp.post("/bianca/imports")
@require_permission("bianca.create")
def bianca_import_create():
    """Makes a draft from the workbook; 422 with the list of problems while anything is
    missing or wrong."""
    try:
        filename, data = _upload()
    except ValidationFailed as err:
        activity.record_failure(
            "uploaded",
            None,
            current_user(),
            error=" ".join(err.details.values()),
            persist=True,
        )
        raise
    bia, result = imports.import_new(data, current_user(), _use_master())
    if bia is None:
        activity.record_failure(
            "uploaded",
            None,
            current_user(),
            filename=filename,
            error=_failure_reason(result),
            persist=True,
        )
        return jsonify(
            error="import_failed", message="The workbook can't be imported.", **result
        ), 422
    activity.log(bia, "uploaded", current_user(), mirror_audit=False)
    activity.record("uploaded", bia, current_user(), filename=filename, status_to=bia.status)
    db.session.commit()
    return jsonify(**_detail(bia), import_result=result), 201


@api_bp.post("/bianca/assessments/<int:bia_id>/import/preview")
@require_permission("bianca.access")
def bianca_import_into_preview(bia_id: int):
    bia = _get(bia_id, edit=True)
    _, data = _upload()
    return jsonify(imports.preview(data, current_user(), bia))


@api_bp.post("/bianca/assessments/<int:bia_id>/import")
@require_permission("bianca.access")
def bianca_import_into(bia_id: int):
    """Replaces an open draft's content with the workbook's."""
    bia = _get(bia_id, edit=True)
    try:
        filename, data = _upload()
    except ValidationFailed as err:
        activity.record_failure(
            "uploaded",
            bia,
            current_user(),
            error=" ".join(err.details.values()),
            persist=True,
        )
        raise
    done, result = imports.import_into(bia, data, current_user(), _use_master())
    if not done:
        activity.record_failure(
            "uploaded",
            bia,
            current_user(),
            filename=filename,
            error=_failure_reason(result),
            persist=True,
        )
        return jsonify(
            error="import_failed", message="The workbook can't be imported.", **result
        ), 422
    activity.log(bia, "uploaded", current_user())
    db.session.commit()
    return jsonify(**_detail(bia), import_result=result)
