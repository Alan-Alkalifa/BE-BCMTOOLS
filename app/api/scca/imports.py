"""Upload Excel: an SCCA from the BCM Tools template of the SCCA Tools workbook.

`GET /api/scca/imports/template` gives the empty workbook of the active configuration (with
the header of `?application_id=` when given). `POST /api/scca/imports/preview` reads a filled
workbook and says what it holds and what is wrong with it, without saving. `POST
/api/scca/imports` sends the same file with the New assessment form's choices (multipart field
`options`, JSON) and creates the draft. `POST /api/scca/assessments/{id}/import` (and
`/import/preview`) replaces an open draft's content with the workbook's.
"""

import io
import json

from flask import jsonify, request, send_file

from ...auth import require_permission
from ...errors import ValidationFailed
from ...extensions import db
from ...models import Application
from ...services.scca import imports
from ...services.scca.reports import excel
from .. import api_bp
from .assessments import (
    _active_version,
    _current_user,
    _detail,
    _get_editable,
    _roles,
)

OPTION_FIELDS = (
    "application_id",
    "application_code",
    "application_name",
    "assessment_reason",
    "due_date",
    "contributor_id",
)


# One workbook plus the form's other fields. Set on the request before the form is parsed, so a
# larger body is refused (413) instead of being spooled to disk first.
UPLOAD_LIMIT = imports.MAX_BYTES + 1024 * 1024


def _upload() -> tuple[bytes, str | None]:
    request.max_content_length = UPLOAD_LIMIT
    file = request.files.get("file")
    if file is None:
        raise ValidationFailed({"file": "Choose the workbook (.xlsx)."})
    return file.read(imports.MAX_BYTES + 1), file.filename


def _options() -> dict:
    try:
        raw = json.loads(request.form.get("options") or "{}")
    except ValueError as error:
        raise ValidationFailed({"options": "Not valid JSON."}) from error
    if not isinstance(raw, dict):
        raise ValidationFailed({"options": "Must be an object."})
    options = {name: raw.get(name) for name in OPTION_FIELDS if raw.get(name) not in (None, "")}
    for name in ("application_id", "contributor_id"):
        if name in options and not isinstance(options[name], int):
            raise ValidationFailed({name: "Must be a number."})
    return options


def _application(application_id) -> Application | None:
    if not application_id:
        return None
    try:
        return db.session.get(Application, int(application_id))
    except (TypeError, ValueError):
        return None


@api_bp.get("/scca/imports/template")
@require_permission("scca.create")
def scca_import_template():
    version = _active_version()
    application = _application(request.args.get("application_id"))
    data = (
        imports.build_template(version, application)
        if application is not None
        else imports.version_template(version)
    )
    return send_file(
        io.BytesIO(data),
        mimetype=excel.MIME_TYPE,
        as_attachment=True,
        download_name=imports.template_filename(version, application),
    )


@api_bp.post("/scca/imports/preview")
@require_permission("scca.create")
def scca_import_preview():
    data, filename = _upload()
    application = _application(_options().get("application_id"))
    return jsonify(imports.preview(data, filename, _active_version(), application))


@api_bp.post("/scca/imports")
@require_permission("scca.create")
def scca_import():
    data, _filename = _upload()
    assessment = imports.run_import(data, _options(), _active_version(), _current_user(), _roles())
    return jsonify(_detail(assessment)), 201


@api_bp.post("/scca/assessments/<int:assessment_id>/import/preview")
@require_permission("scca.access")
def scca_import_into_draft_preview(assessment_id: int):
    assessment = _get_editable(assessment_id)
    data, filename = _upload()
    return jsonify(imports.preview(data, filename, assessment.formula_version, draft=assessment))


@api_bp.post("/scca/assessments/<int:assessment_id>/import")
@require_permission("scca.access")
def scca_import_into_draft(assessment_id: int):
    assessment = _get_editable(assessment_id)
    data, _filename = _upload()
    updated = imports.apply_to_draft(assessment, data, _current_user(), _roles())
    return jsonify(_detail(updated))
