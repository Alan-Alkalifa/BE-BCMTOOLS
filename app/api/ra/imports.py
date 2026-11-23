"""Import from Excel: a building and its RA from the official HO or Cabang workbook.

`POST /api/ra/imports/preview` reads the workbook and says what it holds, what it lacks and what
will be left out, without saving anything. `POST /api/ra/imports` sends the same file with the
review page's choices (multipart field `options`, JSON) and saves, unless the workbook has an
error (a required input missing or unreadable, as SCCA's import). `GET /api/ra/imports/template`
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
from .common import require_kind, require_version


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
