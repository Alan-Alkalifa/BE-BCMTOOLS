"""BIANCA masters from the database: application systems (`applications`) and office
locations (`ra_locations`). Nothing here comes from the Excel workbook."""

from sqlalchemy import or_

from ...extensions import db
from ...models import Application, RaLocation


def applications(q: str | None = None, limit: int = 50):
    query = db.select(Application).where(Application.is_active.is_(True))
    if q:
        term = f"%{q.strip()}%"
        query = query.where(
            or_(Application.application_code.ilike(term), Application.application_name.ilike(term))
        )
    return db.session.scalars(
        query.order_by(Application.application_code, Application.id).limit(limit)
    ).all()


def locations(q: str | None = None, limit: int = 50):
    """Office buildings and branches that are active and approved, and not deleted."""
    query = db.select(RaLocation).where(
        RaLocation.deleted_at.is_(None),
        RaLocation.is_active.is_(True),
        RaLocation.approval_status == "approved",
    )
    if q:
        term = f"%{q.strip()}%"
        query = query.where(or_(RaLocation.name.ilike(term), RaLocation.code.ilike(term)))
    return db.session.scalars(query.order_by(RaLocation.name, RaLocation.id).limit(limit)).all()


def application_by_id(application_id: int | None) -> Application | None:
    return db.session.get(Application, application_id) if application_id else None


def location_by_id(location_id: int | None) -> RaLocation | None:
    row = db.session.get(RaLocation, location_id) if location_id else None
    return row if row is not None and row.deleted_at is None else None


def application_dict(row: Application) -> dict:
    return {
        "id": row.id,
        "code": row.application_code,
        "name": row.application_name,
        "label": f"{row.application_name} ({row.application_code})",
        "category": row.category,
        "rto": row.rto_hours,
        "rpo": row.rpo,
    }


def location_dict(row: RaLocation) -> dict:
    return {
        "id": row.id,
        "code": row.code,
        "name": row.name,
        "label": f"{row.name} ({row.code})" if row.code else row.name,
        "kind": row.kind,
        "city": row.city,
        "province": row.province,
    }
