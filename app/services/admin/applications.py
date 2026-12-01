"""The application master (Administration > Applications) and its link to SCCA.

- Admins add, edit and deactivate applications. An application can exist without an SCCA.
- An SCCA's reason decides how it gets its application (the reason's `lookup` attribute in
  SCCA configuration > Lists): Annual review and System change pick an existing, active
  application; New application types a code that must not exist yet, and gets a new inactive
  row that becomes active when that SCCA is final.
- A final SCCA writes its final characteristics (category, RTO, RPO) to the row, so the next
  SCCA and other SCCAs' interdependencies start from them. A manual edit is overwritten by the
  next final SCCA.
"""

from __future__ import annotations

from sqlalchemy import func, or_
from sqlalchemy.orm import selectinload

from ...errors import ValidationFailed
from ...extensions import db
from ...models import Application, SccaAssessment, User
from . import audit

NEW_APPLICATION = "new_application"


def normalise_code(code: str | None) -> str:
    return (code or "").strip().upper()


def by_code(code: str | None) -> Application | None:
    code = normalise_code(code)
    if not code:
        return None
    return db.session.scalars(
        db.select(Application).where(func.upper(Application.application_code) == code)
    ).first()


def search(
    q: str | None = None,
    active: bool | None = None,
    category: str | None = None,
    exclude_id: int | None = None,
):
    query = db.select(Application)
    if q:
        term = f"%{q.strip()}%"
        query = query.where(
            or_(Application.application_code.ilike(term), Application.application_name.ilike(term))
        )
    if active is not None:
        query = query.where(Application.is_active.is_(active))
    if category:
        query = query.where(Application.category == category)
    if exclude_id is not None:
        query = query.where(Application.id != exclude_id)
    return query.order_by(Application.application_code, Application.id)


def latest_final(application: Application) -> SccaAssessment | None:
    """The application's newest final SCCA."""
    return db.session.scalars(
        db.select(SccaAssessment)
        .where(SccaAssessment.application_id == application.id, SccaAssessment.status == "final")
        .order_by(SccaAssessment.finalised_at.desc(), SccaAssessment.id.desc())
        .limit(1)
    ).first()


def latest_assessment(application: Application) -> SccaAssessment | None:
    """The application's newest SCCA of any status (its header prefills a new one)."""
    return db.session.scalars(
        db.select(SccaAssessment)
        .where(SccaAssessment.application_id == application.id)
        .order_by(SccaAssessment.assessment_date.desc(), SccaAssessment.id.desc())
        .limit(1)
    ).first()


def _latest_by_application(ids, criteria, order_by, options=()) -> dict[int, SccaAssessment]:
    """The first SCCA per application in `ids` under `order_by`, in one query."""
    ids = {i for i in ids if i is not None}
    if not ids:
        return {}
    rank = (
        func.row_number()
        .over(partition_by=SccaAssessment.application_id, order_by=order_by)
        .label("rank")
    )
    ranked = (
        db.select(SccaAssessment.id, rank)
        .where(SccaAssessment.application_id.in_(ids), *criteria)
        .subquery()
    )
    rows = db.session.scalars(
        db.select(SccaAssessment)
        .join(ranked, ranked.c.id == SccaAssessment.id)
        .where(ranked.c.rank == 1)
        .options(*options)
    ).all()
    return {row.application_id: row for row in rows}


def latest_finals(ids) -> dict[int, SccaAssessment]:
    """`latest_final` for many applications at once (application id -> SCCA), with their
    recovery values loaded."""
    return _latest_by_application(
        ids,
        (SccaAssessment.status == "final",),
        (SccaAssessment.finalised_at.desc(), SccaAssessment.id.desc()),
        (selectinload(SccaAssessment.recovery_values),),
    )


def latest_assessments(ids) -> dict[int, SccaAssessment]:
    """`latest_assessment` for many applications at once (application id -> SCCA)."""
    return _latest_by_application(
        ids, (), (SccaAssessment.assessment_date.desc(), SccaAssessment.id.desc())
    )


_UNSET = object()


def _final_row(assessment: SccaAssessment | None):
    if assessment is None:
        return None
    return next((row for row in assessment.recovery_values if row.kind == "final"), None)


def dr_percent(value: str | None, cfg=None) -> str | None:
    """The final characteristic's DR capacity (a list code such as "100%" or "50% - 50%") as
    the percentage an interdependency row stores ("100", "50"); None for NA or unknown."""
    if not value:
        return None
    if cfg is not None:
        percent = cfg.attr("dr_capacity", value, "percent")
        if percent is not None:
            number = float(percent)
            return str(int(number)) if number == int(number) else str(number)
        if cfg.item("dr_capacity", value) is not None:
            return None
    digits = "".join(ch for ch in value.split("%")[0] if ch.isdigit() or ch == ".")
    return digits or None


def characteristics(application: Application, cfg=None, *, final=_UNSET) -> dict:
    """What an interdependency row takes when this application is picked: the final category,
    RTO, RPO and DR capacity of its latest final SCCA (the master's values when it has none).
    Pass `final` (from `latest_finals`) when it is already loaded."""
    if final is _UNSET:
        final = latest_final(application)
    row = _final_row(final)
    if final is not None:
        return {
            "criticality_category": final.final_category or application.category,
            "rto": (row.rto if row and row.rto else application.rto_hours),
            "rpo": (row.rpo if row and row.rpo else application.rpo),
            "dr_capacity": dr_percent(row.dr_capacity if row else None, cfg),
            "final": {
                "id": final.id,
                "ref_no": final.ref_no,
                "finalised_at": final.finalised_at.isoformat() + "Z"
                if final.finalised_at
                else None,
            },
        }
    return {
        "criticality_category": application.category,
        "rto": application.rto_hours,
        "rpo": application.rpo,
        "dr_capacity": dr_percent(row.dr_capacity if row else None, cfg),
        "final": (
            {
                "id": final.id,
                "ref_no": final.ref_no,
                "finalised_at": final.finalised_at.isoformat() + "Z"
                if final.finalised_at
                else None,
            }
            if final
            else None
        ),
    }


# --- Administration > Applications ------------------------------------------------------------


def _check_values(values: dict, cfg) -> None:
    errors = {}
    for field, name in (("category", "category"), ("rto_hours", "hours"), ("rpo", "rpo")):
        if field in values:
            error = cfg.check(name, values[field]) if cfg is not None else None
            if error:
                errors[field] = error
    if errors:
        raise ValidationFailed(errors)


def create(values: dict, actor: User | None, cfg=None) -> Application:
    values = dict(values)
    values["application_code"] = normalise_code(values.get("application_code"))
    if by_code(values["application_code"]) is not None:
        raise ValidationFailed(
            {"application_code": f"Application code {values['application_code']} already exists."}
        )
    _check_values(values, cfg)
    application = Application(**values, created_by=actor, updated_by=actor)
    db.session.add(application)
    db.session.flush()
    audit.record(
        "application.created",
        actor,
        target=application,
        detail={"code": application.application_code, "name": application.application_name},
    )
    db.session.commit()
    return application


def in_use(application: Application) -> bool:
    from ...models import SccaInterdependency

    used = db.session.scalar(
        db.select(func.count(SccaAssessment.id)).where(
            SccaAssessment.application_id == application.id
        )
    )
    linked = db.session.scalar(
        db.select(func.count(SccaInterdependency.id)).where(
            SccaInterdependency.application_id == application.id
        )
    )
    return bool(used or linked)


def update(application: Application, values: dict, actor: User | None, cfg=None) -> Application:
    values = dict(values)
    if "application_code" in values:
        code = normalise_code(values["application_code"])
        if code != application.application_code:
            if in_use(application):
                raise ValidationFailed(
                    {"application_code": "An SCCA uses this application, so its code can't change."}
                )
            other = by_code(code)
            if other is not None and other.id != application.id:
                raise ValidationFailed(
                    {"application_code": f"Application code {code} already exists."}
                )
        values["application_code"] = code
    _check_values(values, cfg)
    changed = {
        field: [getattr(application, field), value]
        for field, value in values.items()
        if getattr(application, field) != value
    }
    for field, value in values.items():
        setattr(application, field, value)
    application.updated_by = actor
    if changed:
        audit.record(
            "application.updated",
            actor,
            target=application,
            detail={"code": application.application_code, "changes": changed},
        )
    db.session.commit()
    return application


def delete(application: Application, actor: User | None) -> None:
    if in_use(application):
        raise ValidationFailed(
            {"application": "An SCCA refers to this application. Deactivate it instead."}
        )
    audit.record(
        "application.deleted",
        actor,
        target=application,
        detail={"code": application.application_code, "name": application.application_name},
    )
    db.session.delete(application)
    db.session.commit()


# --- SCCA ------------------------------------------------------------------------------------


def looks_up(cfg, reason: str | None) -> bool:
    """Whether an SCCA with this reason picks an existing application."""
    if not reason:
        return False
    return bool(cfg.attr("assessment_reason", reason, "lookup", reason != NEW_APPLICATION))


def _provisional_for(assessment: SccaAssessment) -> Application | None:
    """The inactive row this draft created for its new application (no final SCCA and no other
    SCCA uses it), which follows the draft's code and name until it is final."""
    application = assessment.application
    if application is None or application.is_active or application.final_assessment_id:
        return None
    others = db.session.scalar(
        db.select(func.count(SccaAssessment.id)).where(
            SccaAssessment.application_id == application.id,
            SccaAssessment.id != (assessment.id or 0),
        )
    )
    return None if others else application


def link(assessment: SccaAssessment, application_id: int | None, cfg, actor: User | None) -> None:
    """Give the SCCA its application, as its reason says (see the module docstring)."""
    provisional = _provisional_for(assessment)
    if looks_up(cfg, assessment.assessment_reason):
        chosen = db.session.get(Application, application_id) if application_id else None
        if chosen is None and application_id is None:
            if assessment.application is not None and provisional is None:
                chosen = assessment.application
            else:
                chosen = by_code(assessment.application_code)
        if chosen is None:
            raise ValidationFailed({"application_id": "Pick an existing application."})
        if not chosen.is_active and chosen.id != assessment.application_id:
            raise ValidationFailed(
                {"application_id": f"{chosen.application_code} is inactive. Pick another one."}
            )
        if chosen.id == (provisional.id if provisional else None):
            raise ValidationFailed(
                {
                    "application_id": f"{chosen.application_code} is not in the application list"
                    " yet. Pick New application."
                }
            )
        assessment.application = chosen
        assessment.application_code = chosen.application_code
        assessment.application_name = chosen.application_name
        if provisional is not None:
            db.session.delete(provisional)
        return

    code = normalise_code(assessment.application_code)
    if not code:
        raise ValidationFailed({"application_code": "Required."})
    existing = by_code(code)
    if existing is not None and existing is not provisional:
        raise ValidationFailed(
            {
                "application_code": f"Application code {code} already exists. Pick Annual review"
                " or System change instead."
            }
        )
    application = provisional
    if application is None:
        application = Application(is_active=False, created_by=actor)
        db.session.add(application)
    application.application_code = code
    application.application_name = assessment.application_name
    application.description = assessment.application_description
    application.updated_by = actor
    assessment.application = application
    assessment.application_code = code


def apply_final(assessment: SccaAssessment, actor: User | None = None) -> None:
    """A final SCCA writes its final characteristics to its application."""
    application = assessment.application
    if application is None:
        return
    row = _final_row(assessment)
    before = {
        "category": application.category,
        "rto_hours": application.rto_hours,
        "rpo": application.rpo,
        "is_active": application.is_active,
    }
    first = application.final_assessment_id is None
    application.category = assessment.final_category
    owner = assessment.application_owner_user
    if owner is not None and owner.directorate:
        application.directorate = owner.directorate
    if row is not None:
        application.rto_hours = row.rto
        application.rpo = row.rpo
    application.final_assessment = assessment
    application.is_active = True
    if first:
        application.application_name = assessment.application_name
        application.description = application.description or assessment.application_description
    after = {
        "category": application.category,
        "rto_hours": application.rto_hours,
        "rpo": application.rpo,
        "is_active": application.is_active,
    }
    audit.record(
        "application.final_characteristics",
        actor,
        target=application,
        detail={
            "code": application.application_code,
            "ref_no": assessment.ref_no,
            "changes": {k: [before[k], after[k]] for k in after if before[k] != after[k]},
        },
    )
