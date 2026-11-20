"""Browse HR and manually maintained units, and add a unit at any of the three levels."""

from flask import jsonify
from sqlalchemy.exc import IntegrityError
from werkzeug.exceptions import Conflict

from ...auth import current_user, require_permission
from ...errors import ValidationFailed
from ...extensions import db
from ...models import OrganizationUnit
from ...schemas.common import Name, Schema
from ...services.admin import audit
from ...services.bianca import lookups
from .. import api_bp
from .common import _body


class UnitIn(Schema):
    directorate: Name
    sub_directorate: Name = ""
    org_group: Name = ""


@api_bp.get("/masterdata/organization")
@require_permission("masterdata.access", "masterdata.organization.manage")
def organization_index():
    p = lookups.organization_paths().c
    query = db.select(p.directorate, p.sub_directorate, p.org_group).where(
        p.directorate != ""
    ).order_by(p.directorate, p.sub_directorate, p.org_group)
    return jsonify(items=[dict(row) for row in db.session.execute(query).mappings()])


@api_bp.post("/masterdata/organization")
@require_permission("masterdata.organization.manage")
def organization_add():
    data = _body(UnitIn)
    if not data.directorate or (data.org_group and not data.sub_directorate):
        raise ValidationFailed({"organization": "Choose the parent of the new unit."})

    options = lookups.org_options(data.directorate, data.sub_directorate)
    levels = [
        (data.directorate, options["directorates"]),
        (data.sub_directorate, options["sub_directorates"]),
        (data.org_group, options["groups"]),
    ]
    populated = [(name, choices) for name, choices in levels if name]
    for parent, choices in populated[:-1]:
        if parent not in choices:
            raise ValidationFailed({"organization": "Select an existing parent unit."})
    name, siblings = populated[-1]
    if name.casefold() in {s.casefold() for s in siblings}:
        raise Conflict("This unit already exists under the selected parent.")

    row = OrganizationUnit(**data.model_dump())
    db.session.add(row)
    try:
        db.session.flush()
        audit.record(
            "admin.organization.create", current_user(), target=row, detail=data.model_dump()
        )
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        raise Conflict("This unit already exists under the selected parent.") from None
    return jsonify(id=row.id, **data.model_dump()), 201
