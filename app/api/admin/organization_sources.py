"""Administration > Organization structure: the directory and HR data, and the Unit check
(services/bianca/org_sources.py; spec docs/dev-plan/specs/2026-12-10-struktur-organisasi-fase-2.md).

The unit changes a directory upload proposes are read and decided through the existing
`/masterdata/organization/detected` routes (api/admin/organization.py). Reading needs
`masterdata.access` or `masterdata.organization.manage`; uploading and choosing the HR unit for
a person need `masterdata.organization.manage` (D98 Q8).
"""

from flask import jsonify, request

from ...auth import current_user, require_permission
from ...errors import ValidationFailed
from ...extensions import db
from ...schemas.common import Schema, text
from ...services.bianca import org_sources
from .. import api_bp
from .common import _body

BASE = "/masterdata/organization"
READ = ("masterdata.access", "masterdata.organization.manage")
MANAGE = "masterdata.organization.manage"
MAX_BYTES = 10 * 1024 * 1024


class UseHrIn(Schema):
    reason: text(1000)  # type: ignore[valid-type]  # pydantic constrained type


@api_bp.get(f"{BASE}/sources")
@require_permission(*READ)
def organization_sources():
    return jsonify(org_sources.status())


@api_bp.post(f"{BASE}/sources/<source>")
@require_permission(MANAGE)
def organization_source_upload(source: str):
    if source not in org_sources.SOURCES:
        raise ValidationFailed({"source": "Choose the directory or the HR data."})
    upload = request.files.get("file")
    if upload is None or not upload.filename:
        raise ValidationFailed({"file": "Choose the export file (.xlsx or .csv)."})
    if not upload.filename.lower().endswith((".xlsx", ".csv")):
        raise ValidationFailed({"file": "Use the export as .xlsx or .csv."})
    data = upload.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ValidationFailed({"file": "Use a file of 10 MB or less."})
    row = org_sources.upload(source, upload.filename, data, current_user())
    db.session.commit()
    return jsonify({**(org_sources.serialize_upload(row) or {}), **org_sources.status()}), 201


@api_bp.get(f"{BASE}/unit-check")
@require_permission(*READ)
def organization_unit_check():
    args = request.args
    filters = {
        "view": args.get("view"),
        "q": args.get("q"),
        "level": args.get("level"),
        "using_hr": args.get("using_hr") in ("1", "true"),
    }
    return jsonify(org_sources.unit_check(filters))


@api_bp.post(f"{BASE}/unit-check/<nip>/use-hr")
@require_permission(MANAGE)
def organization_unit_check_use_hr(nip: str):
    data = _body(UseHrIn)
    row = org_sources.use_hr(nip, data.reason, current_user())
    db.session.commit()
    return jsonify(row)


@api_bp.post(f"{BASE}/unit-check/<nip>/stop-hr")
@require_permission(MANAGE)
def organization_unit_check_stop_hr(nip: str):
    row = org_sources.stop_hr(nip, current_user())
    db.session.commit()
    return jsonify(row)
