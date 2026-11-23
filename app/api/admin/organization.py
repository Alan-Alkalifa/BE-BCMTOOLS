"""Master Data operations for the BIA organization register."""

import io

from flask import jsonify, request, send_file
from openpyxl import Workbook
from openpyxl.styles import Font
from pydantic import Field
from sqlalchemy.exc import IntegrityError
from werkzeug.exceptions import Conflict, NotFound

from ...auth import current_user, require_permission
from ...errors import ValidationFailed
from ...extensions import db
from ...models import OrganizationUnit, User
from ...schemas.common import Medium, Name, Schema, text
from ...services.admin import audit
from ...services.bianca import lookups
from ...services.bianca import organization as org
from .. import api_bp
from .common import _body


class UnitPath(Schema):
    directorate: Name
    sub_directorate: Name = ""
    org_group: Name = ""


class UnitIn(UnitPath):
    code: Medium | None = None
    description: text(2000) | None = None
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
    row = OrganizationUnit(**_values(data))
    db.session.add(row)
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
    row = db.session.get(OrganizationUnit, existing["id"]) if existing["id"] is not None else None
    if row is None:
        row = OrganizationUnit(hr_overlay=existing["source"] == "hr")
        db.session.add(row)
    for key, value in _values(data.unit).items():
        setattr(row, key, value)
    if new != old:
        field = org.FIELDS[size - 1]
        prefix = [
            getattr(OrganizationUnit, k) == v
            for k, v in zip(org.FIELDS[:size], old[:size], strict=True)
        ]
        with db.session.no_autoflush:
            descendants = db.session.scalars(db.select(OrganizationUnit).where(*prefix)).all()
        for child in descendants:
            setattr(child, field, new[size - 1])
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
    for other, row in register.items():
        if other == old or org.depth(other) != size or other[: size - 1] != path[: size - 1]:
            continue
        if other[size - 1].casefold() == path[size - 1].casefold():
            raise Conflict("This unit already exists under the selected parent.")
        code = row["code"]
        if data.code and code and data.code.casefold() == code.casefold():
            raise ValidationFailed({"code": "This code already exists under the selected parent."})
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
                    row["source"].upper(),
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
