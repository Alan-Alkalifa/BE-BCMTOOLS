"""Administration > Organization structure > Import from HR: upload a unit list, see what it
changes, then confirm or discard it (services/bianca/org_imports.py).

The API and permission codes stay under `masterdata.*` (the page moved, the contract did not):
reading needs `masterdata.access` or `masterdata.organization.manage`; uploading, confirming,
discarding and downloading the original file need `masterdata.organization.manage`.
"""

import io
from datetime import date

from flask import jsonify, request, send_file
from pydantic import Field
from werkzeug.exceptions import NotFound

from ...auth import current_user, require_permission
from ...errors import ValidationFailed
from ...extensions import db
from ...models import OrganizationImport
from ...schemas.common import Schema, text
from ...services.bianca import org_imports
from .. import api_bp
from .common import _body, _page

BASE = "/masterdata/organization/imports"
READ = ("masterdata.access", "masterdata.organization.manage")
MANAGE = "masterdata.organization.manage"
MAX_BYTES = 10 * 1024 * 1024
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


class PairIn(Schema):
    closed: text(300)  # type: ignore[valid-type]  # pydantic constrained type
    new: text(300)  # type: ignore[valid-type]  # pydantic constrained type


class ConfirmIn(Schema):
    skip: list[text(300)] = Field(default_factory=list, max_length=20_000)  # type: ignore[valid-type]  # pydantic constrained type
    pairs: list[PairIn] = Field(default_factory=list, max_length=20_000)


class PreviewIn(Schema):
    pairs: list[PairIn] = Field(default_factory=list, max_length=20_000)


def _import(import_id: int) -> OrganizationImport:
    imp = db.session.get(OrganizationImport, import_id)
    if imp is None:
        raise NotFound("Import not found.")
    return imp


def _view(imp: OrganizationImport, pairs: list[tuple[str, str]] | None = None) -> dict:
    rows = org_imports.preview(imp, pairs) if imp.status == "preview" else []
    return {**org_imports.serialize(imp), "rows": rows}


@api_bp.get(BASE)
@require_permission(*READ)
def organization_imports():
    query = db.select(OrganizationImport).order_by(OrganizationImport.id.desc())
    status = request.args.get("status")
    if status in ("preview", "confirmed", "discarded"):
        query = query.where(OrganizationImport.status == status)
    page, meta = _page(query, 20)
    return jsonify(items=[org_imports.serialize(imp) for imp in page.items], **meta)


@api_bp.get(f"{BASE}/template.xlsx")
@require_permission(*READ)
def organization_imports_template():
    return send_file(
        io.BytesIO(org_imports.template()),
        as_attachment=True,
        download_name="Organization-units-template.xlsx",
        mimetype=XLSX,
    )


@api_bp.post(BASE)
@require_permission(MANAGE)
def organization_import_upload():
    form = request.form
    source = form.get("source", "hr")
    if source != "hr":
        # Stage 3 brings the LDAP export and its comparison; until then only HR uploads.
        raise ValidationFailed({"source": "Only the HR unit list can be uploaded for now."})
    upload = request.files.get("file")
    if upload is None or not upload.filename:
        raise ValidationFailed({"file": "Choose the unit list (.xlsx or .csv)."})
    if not upload.filename.lower().endswith((".xlsx", ".csv")):
        raise ValidationFailed({"file": "Use the unit list as .xlsx or .csv."})
    try:
        effective_date = date.fromisoformat(form.get("effective_date", ""))
    except ValueError:
        raise ValidationFailed(
            {"effective_date": "Enter the date the structure applies from."}
        ) from None
    data = upload.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ValidationFailed({"file": "Use a file of 10 MB or less."})
    reference = (form.get("reference") or "")[:255]
    imp = org_imports.upload(
        source, upload.filename, data, effective_date, reference, current_user()
    )
    db.session.commit()
    return jsonify(_view(imp)), 201


@api_bp.get(f"{BASE}/<int:import_id>")
@require_permission(*READ)
def organization_import(import_id: int):
    return jsonify(_view(_import(import_id)))


@api_bp.post(f"{BASE}/<int:import_id>/preview")
@require_permission(*READ)
def organization_import_preview(import_id: int):
    """The preview as it would be with these pairs: changes nothing."""
    data = _body(PreviewIn)
    return jsonify(_view(_import(import_id), [(pair.closed, pair.new) for pair in data.pairs]))


@api_bp.post(f"{BASE}/<int:import_id>/confirm")
@require_permission(MANAGE)
def organization_import_confirm(import_id: int):
    data = _body(ConfirmIn)
    imp = org_imports.confirm(
        _import(import_id),
        skip=list(data.skip),
        pairs=[(pair.closed, pair.new) for pair in data.pairs],
        actor=current_user(),
    )
    db.session.commit()
    return jsonify(_view(imp))


@api_bp.post(f"{BASE}/<int:import_id>/discard")
@require_permission(MANAGE)
def organization_import_discard(import_id: int):
    imp = org_imports.discard(_import(import_id), current_user())
    db.session.commit()
    return jsonify(_view(imp))


@api_bp.get(f"{BASE}/<int:import_id>/file")
@require_permission(MANAGE)
def organization_import_file(import_id: int):
    imp = _import(import_id)
    csv = imp.file_name.lower().endswith(".csv")
    return send_file(
        io.BytesIO(imp.file),
        as_attachment=True,
        download_name=imp.file_name,
        mimetype="text/csv" if csv else XLSX,
    )
