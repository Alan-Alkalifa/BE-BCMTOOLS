"""Import from Excel: a building and its RA from the official HO or Cabang workbook.

`POST /api/ra/imports/preview` reads the workbook and says what it holds, what it lacks and what
will be left out, without saving anything. `POST /api/ra/imports` sends the same file with the
review page's choices (multipart field `options`, JSON) and saves, unless the workbook has an
error (a required input missing or unreadable, as SCCA's import).
`POST /api/ra/assessments/{id}/import` (and `/import/preview`) replaces an open draft's ratings
with the workbook's, as SCCA's Upload Excel on a draft. `GET /api/ra/imports/template`
gives the empty workbook to fill in.
"""

import io

from flask import jsonify, request, send_file

from ...auth import current_permissions, current_user, require_permission
from ...errors import ValidationFailed
from ...services.ra import imports
from ...services.ra.access import ANY_EDIT
from ...services.ra.reports import excel
from .. import api_bp
from .common import detail, get_editable, require_kind, require_version


def _upload() -> tuple[bytes, str | None]:
    file = request.files.get("file")
    if file is None:
        raise ValidationFailed({"file": "Choose the workbook (.xlsx)."})
    return file.read(imports.MAX_BYTES + 1), file.filename


@api_bp.get("/ra/imports/template")
@require_permission(*ANY_EDIT)
def ra_import_template():
    """The official workbook of `kind` (head_office or branch) with nothing filled in, on the
    active configuration: fill it in by hand, then import it."""
    kind = request.args.get("kind", "head_office")
    if kind not in excel.TEMPLATE_FILES:
        raise ValidationFailed({"kind": "Choose head_office or branch."})
    require_kind(kind, "edit")
    version = require_version(kind)
    return send_file(
        io.BytesIO(excel.build_template(version)),
        mimetype=excel.MIME_TYPE,
        as_attachment=True,
        download_name=excel.template_filename(version),
    )


@api_bp.post("/ra/imports/preview")
@require_permission(*ANY_EDIT)
def ra_import_preview():
    data, filename = _upload()
    workbook_kind = imports.read_workbook(data).kind
    require_kind(workbook_kind, "edit")
    require_version(workbook_kind)
    return jsonify(imports.preview(data, filename, current_user()))


@api_bp.post("/ra/imports")
@require_permission(*ANY_EDIT)
def ra_import():
    data, filename = _upload()
    options = imports.parse_options(request.form.get("options"))
    kind = imports.read_workbook(data).kind
    require_kind(kind, "edit")
    require_version(kind)
    result = imports.run_import(
        data, filename, options, kind, current_user(), current_permissions()
    )
    return jsonify(result), 201


@api_bp.post("/ra/assessments/<int:assessment_id>/import/preview")
@require_permission(*ANY_EDIT)
def ra_import_into_draft_preview(assessment_id: int):
    """Read a workbook for replacing this draft (its assessor or LICOM, while a draft): the
    same answer as the preview, with `draft`. A workbook of the other kind is refused."""
    assessment = get_editable(assessment_id)
    data, filename = _upload()
    return jsonify(imports.preview(data, filename, current_user(), draft=assessment))


@api_bp.post("/ra/assessments/<int:assessment_id>/import")
@require_permission(*ANY_EDIT)
def ra_import_into_draft(assessment_id: int):
    """Replace the draft's hazard ratings, existing mitigation and action plans with the
    workbook's (multipart `file`; `replace_profile=true` replaces the building's contacts and LCP
    sheets too). The building, reason, dates, people and review years stay. Logged as
    `ra.draft_replaced_from_workbook`."""
    assessment = get_editable(assessment_id)
    data, filename = _upload()
    replace_profile = (request.form.get("replace_profile") or "").lower() in ("1", "true", "yes")
    updated = imports.apply_to_draft(assessment, data, filename, replace_profile, current_user())
    return jsonify(detail(updated))
