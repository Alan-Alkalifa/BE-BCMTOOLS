"""Administration > SCCA migration: signed SCCA workbooks brought into BCM Tools in one run.

`GET .../manifest` gives the empty manifest sheet. `POST .../preview` takes the workbooks
(`files`, repeated; .xlsx or .zip) and the manifest (`manifest`, optional) and says what a run
would do with each, saving nothing (`?format=xlsx`: the same as a workbook to share). `POST
.../runs` sends the same upload with the review's choices (`options`, JSON: `skip` and `draft`,
lists of file names) and saves. `GET .../runs` lists the runs; `POST .../runs/{id}/undo`
reverses one.

A proxy in front of the API limits one request's size, so the page sends a run in parts:
`POST .../runs/start`, then `POST .../runs/{id}/files` per workbook (oldest first), then `POST
.../runs/{id}/finish`, which saves the interdependency links and the totals.
"""

import io
import json

from flask import jsonify, request, send_file

from ...auth import current_user, require_permission
from ...errors import ValidationFailed
from ...extensions import db
from ...models import SccaMigrationRun
from ...services.scca import imports, migration
from .. import api_bp

BASE = "/admin/scca-migration"
MAX_UPLOAD = 400 * 1024 * 1024


def _files() -> tuple[list[tuple[str, bytes]], bytes | None]:
    uploads = request.files.getlist("files")
    if not uploads:
        raise ValidationFailed({"files": "Choose the workbooks (.xlsx, or a .zip of them)."})
    files, total = [], 0
    for upload in uploads:
        zipped = (upload.filename or "").lower().endswith(".zip")
        data = upload.read((MAX_UPLOAD if zipped else imports.MAX_BYTES) + 1)
        total += len(data)
        if total > MAX_UPLOAD:
            raise ValidationFailed({"files": "This upload is over 400 MB. Split it in runs."})
        files.append((upload.filename or "workbook.xlsx", data))
    manifest = request.files.get("manifest")
    return files, (manifest.read(imports.MAX_BYTES + 1) if manifest is not None else None)


def _options() -> dict:
    try:
        raw = json.loads(request.form.get("options") or "{}")
    except ValueError as error:
        raise ValidationFailed({"options": "Not valid JSON."}) from error
    options = {}
    for name in ("skip", "draft"):
        value = raw.get(name, []) if isinstance(raw, dict) else []
        if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
            raise ValidationFailed({name: "Must be a list of file names."})
        options[name] = value
    return options


@api_bp.get(f"{BASE}/manifest")
@require_permission("scca.migrate")
def scca_migration_manifest():
    return send_file(
        io.BytesIO(migration.manifest_template()),
        mimetype=migration.XLSX,
        as_attachment=True,
        download_name="SCCA_Migration-manifest.xlsx",
    )


@api_bp.post(f"{BASE}/preview")
@require_permission("scca.migrate")
def scca_migration_preview():
    files, manifest = _files()
    items = migration.plan(files, manifest, current_user(), _options())
    if request.args.get("format") == "xlsx":
        return send_file(
            io.BytesIO(migration.report(items)),
            mimetype=migration.XLSX,
            as_attachment=True,
            download_name="SCCA_Migration-dry-run.xlsx",
        )
    return jsonify(migration.summary(items))


@api_bp.post(f"{BASE}/runs")
@require_permission("scca.migrate")
def scca_migration_run():
    files, manifest = _files()
    record = migration.run(files, manifest, current_user(), _options())
    return jsonify(migration.run_view(record)), 201


@api_bp.get(f"{BASE}/runs")
@require_permission("scca.migrate")
def scca_migration_runs():
    rows = db.session.scalars(
        db.select(SccaMigrationRun).order_by(SccaMigrationRun.id.desc()).limit(50)
    ).all()
    return jsonify(items=[migration.run_view(row) for row in rows])


@api_bp.post(f"{BASE}/runs/<int:run_id>/undo")
@require_permission("scca.migrate")
def scca_migration_undo(run_id: int):
    record = db.get_or_404(SccaMigrationRun, run_id)
    return jsonify(migration.run_view(migration.undo(record, current_user())))


@api_bp.post(f"{BASE}/runs/start")
@require_permission("scca.migrate")
def scca_migration_start():
    return jsonify(migration.run_view(migration.start(current_user()))), 201


@api_bp.post(f"{BASE}/runs/<int:run_id>/files")
@require_permission("scca.migrate")
def scca_migration_add(run_id: int):
    record = db.get_or_404(SccaMigrationRun, run_id)
    files, manifest = _files()
    rows = migration.add(record, files, manifest, current_user(), _options())
    return jsonify(items=[{k: v for k, v in row.items() if k != "pending_links"} for row in rows])


@api_bp.post(f"{BASE}/runs/<int:run_id>/finish")
@require_permission("scca.migrate")
def scca_migration_finish(run_id: int):
    record = db.get_or_404(SccaMigrationRun, run_id)
    return jsonify(migration.run_view(migration.finish(record, current_user())))
