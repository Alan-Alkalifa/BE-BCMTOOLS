"""BIANCA lookups for applications, approved RA locations, the HR/BIA organization and users."""

from sqlalchemy import case, func, or_
from sqlalchemy.orm import aliased

from ...extensions import db
from ...models import Application, OrganizationUnit, RaLocation, RaOccupantUnit, User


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
        "address": row.address,  # the Sign Off Page's "Alamat Lengkap"
    }


# --- Organisation (Directorate > Sub Directorate > Group) ---------------------------------


def organization_paths():
    """Current master and HR paths. Older profiles can have a missing parent."""
    parent = aliased(OrganizationUnit)
    hidden = (
        db.select(parent.id)
        .where(
            parent.directorate == OrganizationUnit.directorate,
            or_(
                parent.sub_directorate == "",
                parent.sub_directorate == OrganizationUnit.sub_directorate,
            ),
            or_(parent.org_group == "", parent.org_group == OrganizationUnit.org_group),
            parent.is_active.is_(False),
            parent.hr_overlay.is_(False),
        )
        .exists()
    )
    master = db.select(
        OrganizationUnit.directorate, OrganizationUnit.sub_directorate, OrganizationUnit.org_group
    ).where(OrganizationUnit.hr_overlay.is_(False), ~hidden)
    hr = db.select(User.directorate, User.sub_directorate, User.org_group).where(
        User.is_active.is_(True)
    )
    return master.union(hr).subquery()


def org_options(directorate: str | None = None, sub_directorate: str | None = None) -> dict:
    paths = organization_paths().c

    def choices(column, *conditions):
        query = db.select(column).distinct().where(column != "", *conditions).order_by(column)
        return list(db.session.scalars(query))

    out = {"directorates": choices(paths.directorate), "sub_directorates": [], "groups": []}
    if directorate:
        out["sub_directorates"] = choices(paths.sub_directorate, paths.directorate == directorate)
        if sub_directorate:
            out["groups"] = choices(
                paths.org_group,
                paths.directorate == directorate,
                paths.sub_directorate == sub_directorate,
            )
    return out


def org_options_groups() -> list[str]:
    group = organization_paths().c.org_group
    return list(db.session.scalars(db.select(group).distinct().where(group != "").order_by(group)))


def org_description(
    directorate: str | None, sub_directorate: str | None, group: str | None
) -> str | None:
    """The Group's description in Master data > Organization structure; None when it has none
    (the BIA's Group description is then typed)."""
    if not (directorate and sub_directorate and group):
        return None
    text = db.session.scalar(
        db.select(OrganizationUnit.description).where(
            OrganizationUnit.directorate == directorate,
            OrganizationUnit.sub_directorate == sub_directorate,
            OrganizationUnit.org_group == group,
            OrganizationUnit.is_active.is_(True),
        )
    )
    return text.strip() or None if text else None


def org_exists(directorate: str | None, sub_directorate: str | None, group: str | None) -> bool:
    if not (directorate and sub_directorate and group):
        return False
    p = organization_paths().c
    return bool(
        db.session.scalar(
            db.select(
                db.exists().where(
                    p.directorate == directorate,
                    p.sub_directorate == sub_directorate,
                    p.org_group == group,
                )
            )
        )
    )


# --- Main location of a Group -------------------------------------------------------------


def _in_service():
    return (
        RaLocation.deleted_at.is_(None),
        RaLocation.is_active.is_(True),
        RaLocation.approval_status == "approved",
    )


def main_location(directorate: str | None, sub_directorate: str | None, group: str | None):
    """Where the Group works, from the database, as (location, floor, source) or None:
    1. a location registered to the Group (ra_locations.org_group), head office first;
    2. a building whose occupants (RA LCP) list the Group, with that floor;
    3. the office most of the Group's people work at (users.office_location), by name."""
    if not group:
        return None
    query = db.select(RaLocation).where(*_in_service(), RaLocation.org_group == group)
    if sub_directorate:
        query = query.where(
            or_(RaLocation.sub_directorate.is_(None), RaLocation.sub_directorate == sub_directorate)
        )
    order = case((RaLocation.kind == "head_office", 0), else_=1)
    if row := db.session.scalars(query.order_by(order, RaLocation.id).limit(1)).first():
        return row, None, "location"

    occupant = db.session.execute(
        db.select(RaLocation, RaOccupantUnit.floor)
        .join(RaOccupantUnit, RaOccupantUnit.location_id == RaLocation.id)
        .where(*_in_service(), func.lower(RaOccupantUnit.unit_name) == group.lower())
        .order_by(RaOccupantUnit.employee_count.desc(), RaLocation.id)
        .limit(1)
    ).first()
    if occupant:
        return occupant[0], occupant[1], "occupants"

    office = db.session.execute(
        db.select(User.office_location, func.count(User.id).label("people"))
        .where(
            User.is_active.is_(True),
            User.org_group == group,
            User.office_location.is_not(None),
            *([User.directorate == directorate] if directorate else []),
            *([User.sub_directorate == sub_directorate] if sub_directorate else []),
        )
        .group_by(User.office_location)
        .order_by(func.count(User.id).desc())
        .limit(1)
    ).first()
    if office:
        row = db.session.scalars(
            db.select(RaLocation)
            .where(*_in_service(), func.lower(RaLocation.name) == office[0].strip().lower())
            .limit(1)
        ).first()
        if row:
            return row, None, "people"
    return None


# --- People (BCM Coordinator and Alternate) -----------------------------------------------


def people(q: str | None = None, group: str | None = None, limit: int = 20):
    """Active users to pick as BCM Coordinator, by name, email, NIP or username. With a
    Group, its people come first."""
    query = db.select(User).where(User.is_active.is_(True))
    if q:
        term = f"%{q.strip()}%"
        query = query.where(
            or_(
                User.display_name.ilike(term),
                User.email.ilike(term),
                User.employee_id.ilike(term),
                User.username.ilike(term),
            )
        )
    order = [User.display_name, User.id]
    if group:
        order.insert(0, case((User.org_group == group, 0), else_=1))
    return db.session.scalars(query.order_by(*order).limit(limit)).all()


def find_person(email: str | None, nik: str | None) -> User | None:
    """The active user with this email or, failing that, this NIK (an Excel upload names the
    BCM Coordinator by them)."""
    for column, value in ((User.email, email), (User.employee_id, nik)):
        value = (value or "").strip()
        if not value:
            continue
        query = db.select(User).where(User.is_active.is_(True))
        if column is User.email:
            query = query.where(func.lower(User.email) == value.lower())
        else:
            query = query.where(User.employee_id == value)
        rows = db.session.scalars(query.limit(2)).all()
        if len(rows) == 1:
            return rows[0]
    return None


def _phone(user: User) -> str | None:
    if user.mobile_phone:
        return user.mobile_phone
    phones = [p for p in (user.business_phones or []) if p]
    return phones[0] if phones else None


def person_dict(user: User) -> dict:
    name = user.display_name or user.email or user.username
    return {
        "id": user.id,
        "name": name,
        "nik": user.employee_id,
        "email": user.email,
        "phone": _phone(user),
        "job_title": user.job_title,
        "org_group": user.org_group,
        "label": f"{name} ({user.employee_id})" if user.employee_id else name,
    }
