"""Master Data operations for the BIA organization register."""

import io
from datetime import date

from flask import jsonify, request, send_file
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from pydantic import Field
from sqlalchemy.exc import IntegrityError
from werkzeug.exceptions import Conflict, NotFound

from ...auth import current_user, require_permission
from ...errors import ValidationFailed
from ...extensions import db
from ...models import OrganizationDetected, OrganizationUnit, User
from ...schemas.common import Medium, Name, Schema, text
from ...services.admin import audit
from ...services.bianca import lookups, org_changes, org_impact, org_sources
from ...services.bianca import organization as org
from ...services.sanitize import append_safe
from .. import api_bp
from .common import _body

# Export labels for a change's source and a unit's origin, in the words the screens use: the
# LDAP data is "Directory" (D96, D97). Before 10 Dec 2026 an LDAP import was written as "Manual".
SOURCE_LABELS = {
    "manual": "Manual",
    "hr_import": "HR data import",
    "ldap_import": "Directory import",
}
ORIGIN_LABELS = {"ldap": "Directory", "hr": "HR data", "manual": "Manual", "bia": "BIA"}


class UnitPath(Schema):
    directorate: Name
    sub_directorate: Name = ""
    org_group: Name = ""


class UnitIn(UnitPath):
    code: Medium | None = None
    description: text(2000) | None = None  # type: ignore[valid-type]  # pydantic constrained type
    owner_id: int | None = Field(default=None, gt=0)
    is_active: bool = True


class UnitUpdate(Schema):
    path: UnitPath
    unit: UnitIn


@api_bp.get("/masterdata/organization")
@require_permission("masterdata.access", "masterdata.organization.manage")
def organization_index():
    if request.args.get("details") == "1":
        return jsonify(items=list(org.register().values()))
    p = lookups.organization_paths().c
    query = (
        db.select(p.directorate, p.sub_directorate, p.org_group)
        .where(p.directorate != "")
        .order_by(p.directorate, p.sub_directorate, p.org_group)
    )
    return jsonify(items=[dict(row) for row in db.session.execute(query).mappings()])


@api_bp.post("/masterdata/organization")
@require_permission("masterdata.organization.manage")
def organization_add():
    data = _body(UnitIn)
    path = _valid_path(data)
    register = org.register()
    parents = list(org.prefixes(path))[:-1]
    if any(not register.get(parent, {}).get("available") for parent in parents):
        raise ValidationFailed({"organization": "Select an active parent unit."})
    _validate_metadata(data, register, path)
    # The change makes the unit's row (services/bianca/org_changes.py); the form adds its details.
    org_changes.record(None, path, actor=current_user())
    row = org.unit_at(path)
    for key, value in _values(data).items():
        setattr(row, key, value)
    _save(row, "create", data)
    return jsonify(id=row.id, **data.model_dump()), 201


@api_bp.put("/masterdata/organization")
@require_permission("masterdata.organization.manage")
def organization_update():
    data = _body(UnitUpdate)
    old, new = _valid_path(data.path), _valid_path(data.unit)
    size = org.depth(old)
    if size != org.depth(new) or old[: size - 1] != new[: size - 1]:
        raise ValidationFailed({"organization": "Moving units between parents is not supported."})
    register = org.register()
    existing = register.get(old)
    if not existing:
        raise NotFound("Organization unit not found.")
    if existing["source"] == "hr" and (old != new or not data.unit.is_active):
        raise ValidationFailed({"organization": "HR manages this unit's name and status."})
    _validate_metadata(data.unit, register, new, old=old)
    if not org_changes.same(old, new):
        org_changes.record(old, new, actor=current_user())
    row = db.session.get(OrganizationUnit, existing["id"]) if existing["id"] is not None else None
    if row is None:
        row = OrganizationUnit(hr_overlay=existing["source"] == "hr")
        db.session.add(row)
    if existing["source"] == "bia" and existing["is_active"] and not data.unit.is_active:
        org_changes.record(new, None, actor=current_user(), move=False)
    if not existing["is_active"] and data.unit.is_active:
        # Reopening is a change of the structure too (audit B2): it needs an active parent and
        # goes into the history as a new unit, keeping the unit's origin.
        parents = list(org.prefixes(new))[:-1]
        if any(not register.get(parent, {}).get("available") for parent in parents):
            raise ValidationFailed({"organization": "Reopen the parent unit first."})
        org_changes.record(None, new, actor=current_user(), origin=row.origin or "manual")
    for key, value in _values(data.unit).items():
        setattr(row, key, value)
    _save(row, "update", data.unit, previous=data.path.model_dump())
    return jsonify(org.register()[new])


def _valid_path(data):
    path = org.path_of(data)
    if not path[0] or (path[2] and not path[1]):
        raise ValidationFailed({"organization": "Choose a name and the parent of the unit."})
    return path


def _values(data):
    return {**data.model_dump(), "code": data.code or None, "description": data.description or None}


def _validate_metadata(data, register, path, old=None):
    size = org.depth(path)
    for other in register:
        if other == old or org.depth(other) != size or other[: size - 1] != path[: size - 1]:
            continue
        if other[size - 1].casefold() == path[size - 1].casefold():
            raise Conflict("This unit already exists under the selected parent.")
    previous_code = ((register.get(old) or {}).get("code") or "").casefold()
    if data.code and data.code.casefold() != previous_code:
        # A code is unique in the whole structure (D98 Q5): Monitoring and reports use it as the
        # Group ID. A duplicate made before 10 Dec 2026 is left alone until someone changes it.
        if any(
            other != old and (row["code"] or "").casefold() == data.code.casefold()
            for other, row in register.items()
        ):
            raise ValidationFailed({"code": "Another unit already uses this code."})
    if data.owner_id is not None:
        owner = db.session.get(User, data.owner_id)
        previous = (register.get(old) or {}).get("owner") or {}
        if owner is None or (not owner.is_active and owner.id != previous.get("id")):
            raise ValidationFailed({"owner_id": "Select an active user from the directory."})


def _save(row, action, data, **detail):
    try:
        db.session.flush()
        audit.record(
            f"admin.organization.{action}",
            current_user(),
            target=row,
            detail={**data.model_dump(), **detail},
        )
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        raise Conflict("This unit already exists under the selected parent.") from None


@api_bp.get("/masterdata/organization/people")
@require_permission("masterdata.organization.manage")
def organization_people():
    return jsonify(
        items=[
            {"id": row.id, "name": row.display_name or row.username, "email": row.email}
            for row in lookups.people(request.args.get("q"))
        ]
    )


@api_bp.get("/masterdata/organization/export.xlsx")
@require_permission("masterdata.access", "masterdata.organization.manage")
def organization_export():
    book = Workbook()
    book.remove(book.active)
    tabs = (
        ("Directorate", ["directorate"]),
        ("Sub Directorate", ["directorate", "sub_directorate"]),
        ("Group", list(org.FIELDS)),
    )
    rows = list(org.register().values())
    for title, fields in tabs:
        sheet = book.create_sheet(title)
        sheet.append(
            [
                *[f.replace("_", " ").title() for f in fields[:-1]],
                "Code",
                "Name",
                "User ID",
                "User name",
                "Email",
                "Description",
                "Source",
                "Is active",
                "Available",
            ]
        )
        for row in rows:
            if row["level"] != fields[-1]:
                continue
            owner = row["owner"] or {}
            sheet.append(
                [
                    *[row[f] for f in fields[:-1]],
                    row["code"],
                    row[fields[-1]],
                    owner.get("id"),
                    owner.get("name"),
                    owner.get("email"),
                    row["description"],
                    ORIGIN_LABELS.get(row["origin"], row["origin"]),
                    row["is_active"],
                    row["available"],
                ]
            )
            for cell in sheet[sheet.max_row]:
                if isinstance(cell.value, str):
                    cell.data_type = "s"
        sheet.freeze_panes = "A2"
        sheet.auto_filter.ref = sheet.dimensions
        for cell in sheet[1]:
            cell.font = Font(bold=True)
            sheet.column_dimensions[cell.column_letter].width = 25
    out = io.BytesIO()
    book.save(out)
    out.seek(0)
    return send_file(
        out,
        as_attachment=True,
        download_name="BIA-Organization.xlsx",
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )


# --- Change history and detected changes ----------------------------------------------------


class PathIn(Schema):
    directorate: Name = ""
    sub_directorate: Name = ""
    org_group: Name = ""


class ChangeIn(Schema):
    previous: PathIn | None = None
    current: PathIn | None = None
    effective_date: date | None = None
    reference: Name | None = None
    note: text(2000) | None = None  # type: ignore[valid-type]  # pydantic constrained type
    require_bia_update: bool = True


def _path_arg(model):
    return org.path_of(model) if model else None


def _history_filters():
    args = request.args
    # One unit's history (the row dialog): ?unit_directorate=…&unit_sub_directorate=…
    path = [args.get(f"unit_{field}", "") for field in org.FIELDS]
    return {
        "q": args.get("q"),
        "kind": args.get("kind"),
        "level": args.get("level"),
        "source": args.get("source"),
        "directorate": args.get("directorate"),
        "from": args.get("from"),
        "to": args.get("to"),
        "path": path if path[0] else None,
    }


def _int(name, default, high=None):
    try:
        value = max(1, int(request.args.get(name, default)))
    except ValueError:
        value = default
    return min(value, high) if high else value


@api_bp.get("/masterdata/organization/changes")
@require_permission("masterdata.access", "masterdata.organization.manage")
def organization_changes():
    page, per_page = _int("page", 1), _int("per_page", 20, 100)
    rows, total = org_changes.history(_history_filters(), page, per_page)
    return jsonify(
        items=[org_changes.serialize(row) for row in rows],
        total=total,
        page=page,
        per_page=per_page,
    )


@api_bp.post("/masterdata/organization/changes")
@require_permission("masterdata.organization.manage")
def organization_change_add():
    data = _body(ChangeIn)
    change = _record(data, "manual")
    db.session.commit()
    return jsonify(org_changes.serialize(change)), 201


def _record(data, source, origin="manual"):
    return org_changes.record(
        _path_arg(data.previous),
        _path_arg(data.current),
        effective_date=data.effective_date,
        reference=data.reference,
        note=data.note,
        source=source,
        actor=current_user(),
        origin=origin,
        require_bia_update=getattr(data, "require_bia_update", True),
    )


@api_bp.get("/masterdata/organization/changes/export.xlsx")
@require_permission("masterdata.access", "masterdata.organization.manage")
def organization_changes_export():
    """The change history as SCCA exports a list: a title block, then the previous path and the
    current one side by side, level by level. The levels the change touches are bold."""
    filters = _history_filters()
    rows, _ = org_changes.history(filters, 1, 0)
    levels = (
        ("directorate", "directorate"),
        ("sub_directorate", "sub directorate"),
        ("org_group", "group"),
    )
    book = Workbook()
    sheet = book.active
    sheet.title = "Change history"
    sheet.append(["Organization structure change history"])
    sheet["A1"].font = Font(bold=True, size=13)
    shown = [
        f"{name.replace('_', ' ')}: {value}"
        for name, value in filters.items()
        if value and name != "path"
    ]
    if filters["path"]:
        shown.append("unit: " + " > ".join(part for part in filters["path"] if part))
    sheet.append([f"Filters: {', '.join(shown) or 'none'}"])
    sheet.append([f"Exported {date.today().isoformat()} · {len(rows)} rows"])
    sheet.append([])
    columns = [
        "Effective date",
        "Type",
        "Level",
        *[f"Previous {label}" for _, label in levels],
        *[f"Current {label}" for _, label in levels],
        "Reference",
        "Note",
        "Source",
        "Recorded by",
        "Recorded at",
    ]
    sheet.append(columns)
    header = sheet.max_row
    for cell in sheet[header]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="790008")
        cell.alignment = Alignment(vertical="center")
    first_level = 4  # column of "Previous directorate"
    for row in rows:
        item = org_changes.serialize(row)
        prev, cur = item["previous"], item["current"]
        append_safe(
            sheet,
            [
                row.effective_date,
                row.kind.title(),
                row.level.replace("org_", "").replace("_", " ").title(),
                *[prev[field] or None for field, _ in levels],
                *[cur[field] or None for field, _ in levels],
                row.reference,
                row.note,
                SOURCE_LABELS.get(row.source, row.source),
                (item["recorded_by"] or {}).get("name"),
                row.recorded_at,
            ],
        )
        line = sheet.max_row
        for index, (field, _) in enumerate(levels):
            if (prev[field] or "").strip().lower() != (cur[field] or "").strip().lower():
                sheet.cell(line, first_level + index).font = Font(color="595959")
                sheet.cell(line, first_level + len(levels) + index).font = Font(bold=True)
    sheet.freeze_panes = sheet.cell(row=header + 1, column=1)
    sheet.auto_filter.ref = (
        f"A{header}:{sheet.cell(header, len(columns)).column_letter}{sheet.max_row}"
    )
    for index, name in enumerate(columns, start=1):
        width = max(
            [len(name)]
            + [len(str(sheet.cell(r, index).value or "")) for r in range(header, sheet.max_row + 1)]
        )
        sheet.column_dimensions[sheet.cell(header, index).column_letter].width = min(width + 2, 48)
    out = io.BytesIO()
    book.save(out)
    out.seek(0)
    return send_file(
        out,
        as_attachment=True,
        download_name="BIA-Organization-history.xlsx",
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )


@api_bp.get("/masterdata/organization/detected")
@require_permission("masterdata.access", "masterdata.organization.manage")
def organization_detected():
    status = request.args.get("status", "pending")
    query = db.select(OrganizationDetected).order_by(
        OrganizationDetected.detected_at.desc(), OrganizationDetected.id.desc()
    )
    if status in ("pending", "confirmed", "dismissed"):
        query = query.where(OrganizationDetected.status == status)
    rows = db.session.scalars(query).all()
    return jsonify(items=[org_changes.serialize_detected(row) for row in rows])


def _detected(detected_id):
    row = db.session.get(OrganizationDetected, detected_id)
    if row is None:
        raise NotFound("Detected change not found.")
    return row


@api_bp.post("/masterdata/organization/detected/<int:detected_id>/confirm")
@require_permission("masterdata.organization.manage")
def organization_detected_confirm(detected_id):
    row = _detected(detected_id)
    data = _body(ChangeIn)
    if data.previous is None and data.current is None:
        data.previous = PathIn(**dict(zip(org.FIELDS, org_changes.prev_of(row), strict=True)))
        data.current = PathIn(**dict(zip(org.FIELDS, org_changes.cur_of(row), strict=True)))
    if row.status != "pending":
        raise Conflict("This change was already handled.")
    directory = row.source_upload_id is not None
    if directory:
        # A directory proposal (10 Dec 2026) is checked against the structure as it is now.
        org_sources.check_still_applies(row)
    change = _record(
        data, "ldap_import" if directory else "hr_import", origin="ldap" if directory else "manual"
    )
    org_changes.resolve(row, "confirmed", current_user(), change)
    db.session.commit()
    return jsonify(org_changes.serialize(change)), 201


@api_bp.post("/masterdata/organization/detected/<int:detected_id>/dismiss")
@require_permission("masterdata.organization.manage")
def organization_detected_dismiss(detected_id):
    row = _detected(detected_id)
    org_changes.resolve(row, "dismissed", current_user())
    db.session.commit()
    return jsonify(org_changes.serialize_detected(row))


@api_bp.get("/masterdata/organization/impact")
@require_permission("masterdata.access", "masterdata.organization.manage")
def organization_impact():
    """The running BIAs a rename, move or closing of this unit would reach (services/bianca/
    org_impact.py), for the warning before a change is recorded or confirmed."""
    path = [request.args.get(field, "") for field in org.FIELDS]
    bias = org_impact.affected(path)
    final_bias = org_impact.affected_final(path)
    return jsonify(
        total=len(bias),
        items=[org_impact.summary(bia) for bia in bias[:50]],
        final_total=len(final_bias),
        final_items=[org_impact.summary(bia) for bia in final_bias[:50]],
    )
