"""BIANCA Manage: create, edit and delete a BIA draft, and show a BIA with what the workbook
works out (category, DAAT, total staff, loss totals).

Who can do what (every endpoint also needs `bianca.access`):
- A BIA belongs to a Group (directorate, sub directorate and group), picked from the database
  (lookups.org_options); a new BIA starts with the creator's own Group.
- The creator edits and deletes it while it is a draft. Nobody edits a BIA in approval or final.
- Holders of `bianca.view_all` open every BIA; everyone else the BIAs of their own Group.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from ...errors import ValidationFailed
from ...extensions import db
from ...models import (
    BiancaAssessment,
    BiancaDependency,
    BiancaFunction,
    BiancaItDependency,
    User,
)
from ...models.bianca import constants as c
from ...schemas.bianca.assessment import AssessmentIn, FunctionIn, ItDependencyIn
from ...services.sanitize import clean_text
from . import calculator as calc
from . import completeness, config, lookups

VIEW_ALL = "bianca.view_all"
HEADER_FIELDS = tuple(
    name for name in AssessmentIn.model_fields if name not in {"functions", "config_version_id"}
)
SCALAR_FUNCTION_FIELDS = tuple(
    name
    for name in FunctionIn.model_fields
    if name not in {"it_dependencies", "dependencies", "category"}
)
DEPENDENCY_FIELDS = tuple(BiancaDependency.__table__.columns.keys())
DEPENDENCY_FIELDS = tuple(name for name in DEPENDENCY_FIELDS if name.startswith(("up_", "down_")))


# --- Access -------------------------------------------------------------------------------


def is_owner(bia: BiancaAssessment, user: User | None) -> bool:
    return user is not None and bia.created_by_id == user.id


def same_group(bia: BiancaAssessment, user: User | None) -> bool:
    return (
        user is not None
        and bool(user.org_group)
        and (bia.directorate, bia.sub_directorate, bia.org_group)
        == (user.directorate, user.sub_directorate, user.org_group)
    )


def can_view(bia: BiancaAssessment, user: User | None, roles: list[str]) -> bool:
    signer = user is not None and any(s.user_id == user.id for s in bia.signoffs)
    return VIEW_ALL in roles or is_owner(bia, user) or same_group(bia, user) or signer


def can_edit(bia: BiancaAssessment, user: User | None) -> bool:
    return bia.status == "draft" and is_owner(bia, user)


def visible_to(query, user: User | None, roles: list[str]):
    if VIEW_ALL in roles:
        return query
    if user is None:
        return query.where(db.false())
    condition = BiancaAssessment.created_by_id == user.id
    from ...models import BiancaSignoff

    condition = (
        condition
        | db.select(BiancaSignoff.id)
        .where(
            BiancaSignoff.assessment_id == BiancaAssessment.id,
            BiancaSignoff.user_id == user.id,
        )
        .exists()
    )
    if user.org_group:
        condition = condition | (
            (BiancaAssessment.directorate == user.directorate)
            & (BiancaAssessment.sub_directorate == user.sub_directorate)
            & (BiancaAssessment.org_group == user.org_group)
        )
    return query.where(condition)


# --- Create, update, delete ---------------------------------------------------------------


def next_ref_no(on: date) -> str:
    prefix = f"BIA-{on.year}-"
    latest = db.session.scalar(
        db.select(BiancaAssessment.ref_no)
        .where(BiancaAssessment.ref_no.like(f"{prefix}%"))
        .order_by(BiancaAssessment.ref_no.desc())
        .limit(1)
    )
    number = int(latest.rsplit("-", 1)[-1]) + 1 if latest else 1
    return f"{prefix}{number:04d}"


ORG_FIELDS = ("directorate", "sub_directorate", "org_group")
# The two people of the Sign Off Page, picked from the user directory (`<role>_id`).
PEOPLE = {"bcm_coordinator": "BCM Coordinator", "bcm_alternate": "Alternate BCM Coordinator"}


def create(
    data: AssessmentIn, user: User, input_method: str = "web", configuration=None
) -> BiancaAssessment:
    if not any(name in data.model_fields_set for name in ORG_FIELDS) and not user.org_group:
        raise ValidationFailed(
            {"org_group": "Pick the Directorate, Sub Directorate and Group of the BIA."}
        )
    bia = BiancaAssessment(
        config_version_id=configuration.version_id if configuration else config.seed().id,
        ref_no=next_ref_no(date.today()),
        directorate=user.directorate,
        sub_directorate=user.sub_directorate,
        org_group=user.org_group,
        status="draft",
        input_method=input_method,
        created_by_id=user.id,
        updated_by_id=user.id,
    )
    db.session.add(bia)
    apply(bia, data)
    db.session.flush()
    return bia


def update(bia: BiancaAssessment, data: AssessmentIn, user: User) -> BiancaAssessment:
    apply(bia, data)
    bia.updated_by_id = user.id
    db.session.flush()
    return bia


def delete(bia: BiancaAssessment) -> None:
    db.session.delete(bia)


def apply(bia: BiancaAssessment, data: AssessmentIn) -> None:
    """Copy what was sent onto the BIA. Fields left out are kept; `functions`, when sent,
    replaces the whole list."""
    sent = data.model_fields_set
    saved_org = tuple(getattr(bia, name) for name in ORG_FIELDS)
    cfg = config.load(bia)
    if data.config_version_id is not None and data.config_version_id != cfg.version_id:
        from werkzeug.exceptions import Conflict

        raise Conflict("The BIA configuration changed. Reload the form before saving.")
    config.validate_content(data, cfg)
    errors: dict[str, str] = {}
    for name in HEADER_FIELDS:
        if name not in sent:
            continue
        value = getattr(data, name)
        if name == "personnel_notes" and value is not None:
            value = {k: clean_text(v) if v else None for k, v in value.items()}
        setattr(bia, name, clean_text(value) if isinstance(value, str) else value)
    if any(name in sent for name in ORG_FIELDS):
        org = tuple(getattr(bia, name) for name in ORG_FIELDS)
        if (bia.id is None or saved_org != org) and not lookups.org_exists(*org):
            errors["org_group"] = (
                "Pick the Directorate, Sub Directorate and Group from the list."
                if all(org)
                else "Pick the Directorate, Sub Directorate and Group."
            )
    for role, label in PEOPLE.items():
        user_id = getattr(bia, f"{role}_id")
        if user_id is None:
            continue
        person = db.session.get(User, user_id)
        if person is None or not person.is_active:
            errors[f"{role}_id"] = f"{label}: pick an active user from the directory."
            continue
        copy_person(bia, role, person)
    if "personnel_counts" in sent and data.personnel_counts is not None:
        for name in c.STAFF_GRADES:
            setattr(bia, name, data.personnel_counts.get(name))
    elif any(name in sent for name in c.STAFF_GRADES):
        counts = dict(bia.personnel_counts or {})
        counts.update({name: getattr(bia, name) for name in c.STAFF_GRADES if name in sent})
        bia.personnel_counts = counts
    for prefix, label in (("main", "Main location"), ("alt", "Alternate location")):
        field, floor = f"{prefix}_location_id", f"{prefix}_floor"
        mode = getattr(bia, f"{prefix}_location_mode")
        value = getattr(bia, field)
        if mode == "work_from_home":
            setattr(bia, field, None)
            setattr(bia, floor, None)
        elif mode == "hyspace" and value is None:
            setattr(bia, floor, None)
        elif value is not None and lookups.location_by_id(value) is None:
            errors[field] = f"{label} doesn't exist."
    if errors:
        raise ValidationFailed(errors)
    if "functions" in sent and data.functions is not None:
        bia.functions = []
        db.session.flush()  # free the old (assessment, seq) slots before reusing them
        bia.functions = [_function(seq, item, cfg) for seq, item in enumerate(data.functions, 1)]
    _refresh(bia)


def copy_person(bia: BiancaAssessment, role: str, person: User) -> None:
    """The picked user's name, NIK, phone and email onto the BIA. What the directory has
    replaces whatever was sent (the form shows it read-only); what it lacks stays as typed."""
    found = lookups.person_dict(person)
    for suffix, key in (("", "name"), ("_nik", "nik"), ("_phone", "phone"), ("_email", "email")):
        if found[key]:
            setattr(bia, f"{role}{suffix}", found[key])


def _function(seq: int, item: FunctionIn, cfg=None) -> BiancaFunction:
    fn = BiancaFunction(seq=seq)
    for name in SCALAR_FUNCTION_FIELDS:
        value = getattr(item, name)
        setattr(fn, name, clean_text(value) if isinstance(value, str) else value)
    fn.category = calc.category_for(fn.expected_mtd, cfg)
    fn.it_dependencies = [_it_row(i, row, fn, cfg) for i, row in enumerate(item.it_dependencies, 1)]
    fn.dependencies = [
        BiancaDependency(seq=i, **{f: _text(getattr(row, f)) for f in DEPENDENCY_FIELDS})
        for i, row in enumerate(item.dependencies, 1)
    ]
    return fn


def _text(value):
    return clean_text(value) if isinstance(value, str) else value


def _it_row(seq: int, row: ItDependencyIn, fn: BiancaFunction, cfg=None) -> BiancaItDependency:
    out = BiancaItDependency(
        seq=seq,
        workaround=row.workaround,
        backlog_hours=row.backlog_hours,
        system_usage=row.system_usage,
        gaps=_text(row.gaps),
    )
    if row.application_id is not None:
        app = lookups.application_by_id(row.application_id)
        if app is None:
            raise ValidationFailed(
                {f"it_dependencies.{seq}.application_id": "Application doesn't exist."}
            )
        out.application_id = app.id
        out.application_name = app.application_name
        out.rto, out.rpo = app.rto_hours, app.rpo
    else:
        out.application_name = _text(row.application_name)
        out.is_other = row.is_other
        out.rto, out.rpo = _text(row.rto), _text(row.rpo)
    _set_daat(out, fn.expected_mtd, cfg)
    return out


def _set_daat(row: BiancaItDependency, expected_mtd, cfg=None) -> None:
    name = (row.application_name or "").strip().upper()
    if name == "NA" and row.application_id is None:
        row.daat_hours = None
        return
    value = calc.daat(expected_mtd, row.rto, row.backlog_hours, cfg).hours
    row.daat_hours = None if value is None else Decimal(str(value))


def _refresh(bia: BiancaAssessment) -> None:
    """Keep what the workbook works out in step with what was entered."""
    cfg = config.load(bia)
    for fn in bia.functions:
        fn.category = calc.category_for(fn.expected_mtd, cfg)
        for row in fn.it_dependencies:
            _set_daat(row, fn.expected_mtd, cfg)


# --- Showing a BIA ------------------------------------------------------------------------


def _num(value):
    return float(value) if isinstance(value, Decimal) else value


def staff_counts(bia: BiancaAssessment) -> dict:
    return (
        dict(bia.personnel_counts)
        if bia.personnel_counts is not None
        else {name: getattr(bia, name) for name in c.STAFF_GRADES}
    )


def function_dict(fn: BiancaFunction, cfg=None) -> dict:
    data = {name: _num(getattr(fn, name)) for name in SCALAR_FUNCTION_FIELDS}
    data["id"] = fn.id
    data["seq"] = fn.seq
    data["category"] = fn.category
    data["within_suggested_mtd"] = calc.mtd_within_suggested(fn.expected_mtd, fn.suggested_mtd, cfg)
    data["it_dependencies"] = [
        {
            "application_id": row.application_id,
            "application_name": row.application_name,
            "is_other": row.is_other,
            "rto": row.rto,
            "rpo": row.rpo,
            "rpo_code": calc.normalize_rpo(row.rpo),
            "workaround": row.workaround,
            "backlog_hours": _num(row.backlog_hours),
            "system_usage": row.system_usage,
            "gaps": row.gaps,
            "daat_hours": _num(row.daat_hours),
            "daat_warnings": calc.daat(fn.expected_mtd, row.rto, row.backlog_hours, cfg).warnings
            if (row.application_name or "").strip().upper() != "NA"
            else [],
        }
        for row in fn.it_dependencies
    ]
    data["dependencies"] = [
        {name: getattr(row, name) for name in DEPENDENCY_FIELDS} for row in fn.dependencies
    ]
    return data


def summary(bia: BiancaAssessment) -> dict:
    """The row of the Manage list."""
    return {
        "id": bia.id,
        "ref_no": bia.ref_no,
        "directorate": bia.directorate,
        "sub_directorate": bia.sub_directorate,
        "org_group": bia.org_group,
        "status": bia.status,
        "pending_role": bia.pending_role,
        "in_revision": bia.in_revision,
        "input_method": bia.input_method,
        "functions": len(bia.functions),
        "highest_category": calc.highest_category([fn.category for fn in bia.functions]),
        "shortest_mtd": calc.shortest_mtd([fn.expected_mtd for fn in bia.functions]),
        "created_at": bia.created_at.isoformat() + "Z" if bia.created_at else None,
        "submitted_at": bia.submitted_at.isoformat() + "Z" if bia.submitted_at else None,
        "finalised_at": bia.finalised_at.isoformat() + "Z" if bia.finalised_at else None,
        "updated_at": bia.updated_at.isoformat() + "Z" if bia.updated_at else None,
        "created_by": bia.created_by.display_name if bia.created_by else None,
    }


def _event_rows(bia: BiancaAssessment) -> list[dict]:
    return [
        {
            "id": ev.id,
            "action": ev.action,
            "role": ev.role,
            "role_title": c.ROLE_TITLES.get(ev.role, ev.role) if ev.role else None,
            "actor": ev.actor.display_name if ev.actor else None,
            "note": ev.note,
            "created_at": ev.created_at.isoformat() + "Z" if ev.created_at else None,
        }
        for ev in bia.events
    ]


def detail(bia: BiancaAssessment, user: User | None, roles: list[str]) -> dict:
    cfg = config.load(bia)
    losses = [fn.loss or [] for fn in bia.functions]
    totals = calc.loss_totals(losses, cfg)
    data = summary(bia)
    data.update({name: getattr(bia, name) for name in HEADER_FIELDS})
    data["config_version_id"], data["config_version"] = cfg.version_id, cfg.code
    data["personnel_counts"] = staff_counts(bia)
    data["personnel_notes"] = bia.personnel_notes or {"staff_others": bia.staff_others_note}
    data["signoff_users"] = bia.signoff_users or {}
    from . import approval

    data["signoffs"] = approval.signoff_rows(bia)
    data["can_decide"] = approval.can_decide(bia, user)
    data["main_location"] = _location(bia.main_location)
    for role in PEOPLE:
        person = bia.coordinator_user if role == "bcm_coordinator" else bia.alternate_user
        data[f"{role}_user"] = lookups.person_dict(person) if person is not None else None
    data["alt_location"] = _location(bia.alt_location)
    data["total_staff"] = calc.total_staff(staff_counts(bia))
    data["loss_totals"] = totals
    data["loss_alerts"] = [calc.loss_alert(value, cfg) for value in totals]
    data["functions"] = [function_dict(fn, cfg) for fn in bia.functions]
    data["events"] = _event_rows(bia)
    data["problems"] = completeness.problems(bia)
    data["warnings"] = completeness.warnings(bia)
    from .submit import assignments

    data["approval_problems"] = assignments(bia, cfg)[1] if bia.status == "draft" else []
    data["can_edit"] = can_edit(bia, user)
    data["can_delete"] = can_edit(bia, user)
    return data


def _location(row) -> dict | None:
    return lookups.location_dict(row) if row is not None else None
