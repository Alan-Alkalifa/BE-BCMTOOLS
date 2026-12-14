"""BIANCA Manage: create, edit and delete a BIA draft, and show a BIA with what the workbook
works out (category, DAAT, total staff, loss totals).

Who can do what (every endpoint also needs `bianca.access`):
- A BIA belongs to a Group (directorate, sub directorate and group), picked from the database
  (lookups.org_options); a new BIA starts with the creator's own Group.
- The creator edits and deletes it while it is a draft. Nobody edits a BIA in approval or final.
- Holders of `bianca.view_all` open every BIA; everyone else the BIAs of their own Group.
"""

from __future__ import annotations

import re
from datetime import date
from decimal import Decimal

from ...errors import ValidationFailed
from ...extensions import db
from ...models import (
    BiancaAlternate,
    BiancaAssessment,
    BiancaDependency,
    BiancaFunction,
    BiancaItDependency,
    User,
)
from ...models.bianca import constants as c
from ...schemas.bianca.assessment import AssessmentIn, FunctionIn, ItDependencyIn
from ...services.sanitize import clean_text
from . import activity, completeness, config, function_master, lookups, org_changes, period
from . import calculator as calc

VIEW_ALL = "bianca.view_all"
HEADER_FIELDS = tuple(
    name
    for name in AssessmentIn.model_fields
    if name not in {"functions", "config_version_id", "bcm_alternates"}
)
ALTERNATE_FIELDS = ("name", "nik", "phone", "phone_2", "email")
SCALAR_FUNCTION_FIELDS = tuple(
    name
    for name in FunctionIn.model_fields
    if name not in {"it_dependencies", "dependencies", "category"}
)
DEPENDENCY_FIELDS = tuple(BiancaDependency.__table__.columns.keys())
DEPENDENCY_FIELDS = tuple(name for name in DEPENDENCY_FIELDS if name.startswith(("up_", "down_")))


# --- Access -------------------------------------------------------------------------------


def is_owner(bia: BiancaAssessment, user: User | None) -> bool:
    """Creator, assigned BCM Coordinator, or Alternate BCM Coordinator of the BIA."""
    if user is None:
        return False
    return user.id in {
        bia.created_by_id,
        bia.bcm_coordinator_id,
        bia.bcm_alternate_id,
        *(row.user_id for row in bia.alternates),
    }


def owner_filter(user_id: int):
    """SQLAlchemy predicate matching BIAs owned/coordinated by ``user_id``."""
    return (
        (BiancaAssessment.created_by_id == user_id)
        | (BiancaAssessment.bcm_coordinator_id == user_id)
        | (BiancaAssessment.bcm_alternate_id == user_id)
        | BiancaAssessment.alternates.any(BiancaAlternate.user_id == user_id)
    )


def non_owner_filter(user_id: int):
    """Null-safe SQLAlchemy predicate excluding BIAs owned/coordinated by ``user_id``."""
    return (
        (BiancaAssessment.created_by_id.is_(None) | (BiancaAssessment.created_by_id != user_id))
        & (
            BiancaAssessment.bcm_coordinator_id.is_(None)
            | (BiancaAssessment.bcm_coordinator_id != user_id)
        )
        & (
            BiancaAssessment.bcm_alternate_id.is_(None)
            | (BiancaAssessment.bcm_alternate_id != user_id)
        )
        & ~BiancaAssessment.alternates.any(BiancaAlternate.user_id == user_id)
    )


def same_group(bia: BiancaAssessment, user: User | None) -> bool:
    return (
        user is not None
        and bool(user.org_group)
        and (bia.directorate, bia.sub_directorate, bia.org_group)
        == (user.directorate, user.sub_directorate, user.org_group)
    )


def can_view(
    bia: BiancaAssessment,
    user: User | None,
    roles: list[str],
    *,
    include_directorate: bool = False,
) -> bool:
    signer = user is not None and any(s.user_id == user.id for s in bia.signoffs)
    same_dir = (
        include_directorate
        and user is not None
        and bool((user.directorate or "").strip())
        and (bia.directorate or "").strip() == (user.directorate or "").strip()
    )
    prev_group = False
    from . import org_changes, shared

    if (
        bia.needs_update
        and user is not None
        and user.org_group
        and bia.directorate
        and bia.sub_directorate
        and bia.org_group
    ):
        bia_org = (bia.directorate, bia.sub_directorate, bia.org_group)
        prev_group = any(
            tuple(p.casefold() for p in prev) == tuple(p.casefold() for p in bia_org)
            for prev in org_changes.previous_paths(
                (user.directorate or "", user.sub_directorate or "", user.org_group or "")
            )
        )
    shared_access = (
        user is not None and bia.status == "final" and shared.has_active_share_access(bia, user)
    )
    return (
        VIEW_ALL in roles
        or is_owner(bia, user)
        or same_group(bia, user)
        or signer
        or same_dir
        or prev_group
        or shared_access
    )


def can_edit(bia: BiancaAssessment, user: User | None) -> bool:
    return bia.status == "draft" and is_owner(bia, user)


def visible_to(
    query,
    user: User | None,
    roles: list[str],
    *,
    include_directorate: bool = False,
):
    if VIEW_ALL in roles:
        return query
    if user is None:
        return query.where(db.false())
    condition = owner_filter(user.id)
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
    from . import shared

    user_dir = (user.directorate or "").strip()
    if include_directorate and user_dir:
        condition = condition | (BiancaAssessment.directorate == user_dir)
    elif user.org_group:
        condition = condition | (
            (BiancaAssessment.directorate == user.directorate)
            & (BiancaAssessment.sub_directorate == user.sub_directorate)
            & (BiancaAssessment.org_group == user.org_group)
        )
        for prev_d, prev_s, prev_g in org_changes.previous_paths(
            (user.directorate or "", user.sub_directorate or "", user.org_group or "")
        ):
            condition = condition | (
                BiancaAssessment.needs_update.is_(True)
                & (BiancaAssessment.directorate == prev_d)
                & (BiancaAssessment.sub_directorate == prev_s)
                & (BiancaAssessment.org_group == prev_g)
            )
    shared_ids = shared.shared_target_ids_for_org(
        (user.directorate or "", user.sub_directorate or "", user.org_group or "")
        if user.org_group
        else None,
        include_directorate=user_dir if include_directorate and user_dir else None,
    )
    if shared_ids:
        condition = condition | (
            BiancaAssessment.status.in_(("final",)) & BiancaAssessment.id.in_(shared_ids)
        )
    return query.where(condition)


# --- Create, update, delete ---------------------------------------------------------------


def next_ref_no(on: date) -> str:
    prefix = f"BIA-{on.year}-"
    refs = db.session.scalars(
        db.select(BiancaAssessment.ref_no).where(BiancaAssessment.ref_no.like(f"{prefix}%"))
    ).all()
    numbers = [int(tail) for ref in refs if ref and (tail := ref.removeprefix(prefix)).isdigit()]
    return f"{prefix}{(max(numbers, default=0) + 1):04d}"


def next_revision_ref_no(parent_ref_no: str | None) -> str:
    """Derive a revision ref keeping the base number (e.g. BIA-2026-0047 -> BIA-2026-0047-R1)."""
    base = re.sub(r"-R\d+$", "", (parent_ref_no or "").strip())
    if not base:
        return next_ref_no(date.today())
    prefix = f"{base}-R"
    existing = db.session.scalars(
        db.select(BiancaAssessment.ref_no).where(BiancaAssessment.ref_no.like(f"{prefix}%"))
    ).all()
    max_rev = max(
        (int(tail) for ref in existing if ref and (tail := ref.removeprefix(prefix)).isdigit()),
        default=0,
    )
    candidate = f"{prefix}{max_rev + 1}"
    if len(candidate) > 20:
        return next_ref_no(date.today())
    return candidate


ORG_FIELDS = ("directorate", "sub_directorate", "org_group")


def picks_any_group(user: User | None) -> bool:
    """Whether `user` may make a BIA for any Group: holders of `bianca.view_all` (BCM Admin,
    BCM Management, the Administrator). Everyone else makes the BIA of their own Group, as their
    profile has it, and can't change it."""
    from ..admin import rbac

    return user is not None and VIEW_ALL in rbac.permission_codes(user)


def own_group_problem(org: tuple, user: User | None) -> str | None:
    """Why `user` can't use the Group `org` (None when it may)."""
    if picks_any_group(user):
        return None
    if user is None or not user.org_group:
        return "Your profile has no Group yet. Ask the administrator to set it to make a BIA."
    own = (user.directorate, user.sub_directorate, user.org_group)
    if tuple(value or None for value in org) != tuple(value or None for value in own):
        return (
            f"A BIA is made for your own Group ({user.org_group}); only a BCM Admin can pick"
            " another Group."
        )
    return None


def _check_org(data: AssessmentIn, current: tuple, user: User | None) -> None:
    """A user who doesn't pick any Group keeps the BIA on their own Group."""
    sent = data.model_fields_set
    if not any(name in sent for name in ORG_FIELDS):
        return
    wanted = tuple(
        getattr(data, name) if name in sent else value
        for name, value in zip(ORG_FIELDS, current, strict=True)
    )
    if tuple(v or None for v in wanted) == tuple(v or None for v in current) and all(current):
        return  # unchanged
    if (problem := own_group_problem(wanted, user)) is not None:
        raise ValidationFailed({"org_group": problem})


# The two people of the Sign Off Page, picked from the user directory (`<role>_id`).
PEOPLE = {"bcm_coordinator": "BCM Coordinator", "bcm_alternate": "Alternate BCM Coordinator"}


def create(
    data: AssessmentIn,
    user: User,
    input_method: str = "web",
    configuration=None,
    *,
    enforce_signer_sod: bool = True,
    check_window: bool = True,
    check_period: bool = True,
) -> BiancaAssessment:
    """A new draft. `check_period=False`: seeded demo BIAs, which are history (one BIA a Group
    a period, period.py)."""
    if not any(name in data.model_fields_set for name in ORG_FIELDS) and not user.org_group:
        problem = own_group_problem((None, None, None), user)
        raise ValidationFailed(
            {"org_group": problem or "Pick the Directorate, Sub Directorate and Group of the BIA."}
        )
    _check_org(data, (None, None, None), user)
    if check_period:  # one BIA a Group a period, refused before anything is made
        sent = data.model_fields_set
        org = tuple(
            (getattr(data, name) if name in sent else getattr(user, name)) or None
            for name in ORG_FIELDS
        )
        upcoming = period.upcoming(org, period.today())  # type: ignore[arg-type]
        if message := period.problem(org, upcoming):  # type: ignore[arg-type]
            raise ValidationFailed({"org_group": message})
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
    for name in ORG_FIELDS:
        if name in data.model_fields_set:
            value = getattr(data, name)
            setattr(bia, name, clean_text(value) if isinstance(value, str) else value)
    if check_window:
        from . import windows

        windows.stamp(bia, windows.check_start(configuration or config.load(bia), bia))
    db.session.add(bia)
    apply(bia, data, enforce_signer_sod=enforce_signer_sod)
    db.session.flush()
    return bia


def update(bia: BiancaAssessment, data: AssessmentIn, user: User) -> BiancaAssessment:
    from . import windows

    windows.ensure_editable(bia)
    before = tuple(getattr(bia, name) for name in ORG_FIELDS)
    _check_org(data, before, user)
    sent = data.model_fields_set
    wanted = tuple(
        (getattr(data, name) if name in sent else value) or None
        for name, value in zip(ORG_FIELDS, before, strict=True)
    )
    if wanted != tuple(value or None for value in before):
        # Moved to another Group: one BIA a Group a period, refused before anything changes.
        upcoming = period.upcoming(wanted, period.today())  # type: ignore[arg-type]
        if message := period.problem(wanted, upcoming, bia.id):  # type: ignore[arg-type]
            raise ValidationFailed({"org_group": message})
    apply(bia, data)
    new_org = tuple(getattr(bia, name) for name in ORG_FIELDS)
    if any(name in data.model_fields_set for name in ORG_FIELDS) and before != new_org:
        windows.stamp(bia, windows.check_start(config.load(bia), bia))
    bia.updated_by_id = user.id
    db.session.flush()
    return bia


def delete(bia: BiancaAssessment) -> None:
    function_master.forget(bia)  # its versions, and the master rows only it had
    db.session.delete(bia)


def apply(bia: BiancaAssessment, data: AssessmentIn, *, enforce_signer_sod: bool = True) -> None:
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
    # Master data > Organization structure describes the Group: its description is the BIA's.
    if description := lookups.org_description(*(getattr(bia, name) for name in ORG_FIELDS)):
        bia.group_description = description
    if (
        "bcm_alternates" not in sent
        and bia.bcm_coordinator_id is not None
        and bia.bcm_coordinator_id == bia.bcm_alternate_id
    ):
        errors["bcm_alternate_id"] = (
            "The Alternate BCM Coordinator must be another person than the BCM Coordinator."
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
    if "bcm_alternates" in sent and data.bcm_alternates is not None:
        set_alternates(bia, data.bcm_alternates, errors)
    elif any(name.startswith("bcm_alternate") for name in sent):
        # A client sending the one Alternate of before: it is the list.
        _sync_alternates_from_columns(bia)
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
    if enforce_signer_sod and "signoff_users" in sent and data.signoff_users is not None:
        from . import approval

        blocked = approval.participant_ids(bia)
        for code, uid in data.signoff_users.items():
            if uid is not None and uid in blocked:
                errors[f"signoff_users.{code}"] = approval.PARTICIPANT_SIGNER_ERROR
    if errors:
        raise ValidationFailed(errors)
    if "functions" in sent and data.functions is not None:
        linked = {fn.lookup_master_id for fn in bia.functions if fn.lookup_master_id}
        made = [
            build_function(seq, item, cfg, linked) for seq, item in enumerate(data.functions, 1)
        ]
        bia.functions = []
        db.session.flush()  # free the old (assessment, seq) slots before reusing them
        bia.functions = made
    _refresh(bia)
    db.session.flush()
    function_master.sync(bia)  # the functions as the master records them


def _joined(values, limit: int) -> str | None:
    """The workbook's one cell for all the Alternates: their values, comma-separated."""
    text = ", ".join(str(value) for value in values if value)
    return text[:limit] or None


def set_alternates(bia: BiancaAssessment, rows: list, errors: dict[str, str]) -> None:
    """The Alternate BCM Coordinators as sent (none, one or more). A picked user's details come
    from the directory; the first one, and all of them comma-separated, fill bcm_alternate_*."""
    entries: list[BiancaAlternate] = []
    seen: set[int] = set()
    for index, row in enumerate(rows):
        entry = BiancaAlternate(seq=index + 1, user_id=row.user_id)
        for name in ALTERNATE_FIELDS:
            value = getattr(row, name)
            setattr(entry, name, clean_text(value) if isinstance(value, str) else value)
        where = f"bcm_alternates.{index}.user_id"
        if row.user_id is not None:
            person = db.session.get(User, row.user_id)
            if person is None or not person.is_active:
                errors[where] = f"Alternate BCM Coordinator {index + 1}: pick an active user."
                continue
            if row.user_id == bia.bcm_coordinator_id:
                errors[where] = (
                    f"Alternate BCM Coordinator {index + 1} must be another person than the"
                    " BCM Coordinator."
                )
            elif row.user_id in seen:
                errors[where] = f"Alternate BCM Coordinator {index + 1} is already in the list."
            seen.add(row.user_id)
            found = lookups.person_dict(person)
            for name in ("name", "nik", "phone", "email"):
                if found[name]:
                    setattr(entry, name, found[name])
        entries.append(entry)
    bia.alternates = entries
    sync_alternate_columns(bia)


def sync_alternate_columns(bia: BiancaAssessment) -> None:
    rows = list(bia.alternates)
    bia.bcm_alternate_id = rows[0].user_id if rows else None
    bia.bcm_alternate = _joined((row.name for row in rows), 255)
    for name in ("nik", "phone", "phone_2"):
        setattr(bia, f"bcm_alternate_{name}", _joined((getattr(row, name) for row in rows), 64))
    bia.bcm_alternate_email = _joined((row.email for row in rows), 255)


def _sync_alternates_from_columns(bia: BiancaAssessment) -> None:
    if bia.bcm_alternate_id is None and not (bia.bcm_alternate or "").strip():
        bia.alternates = []
        return
    bia.alternates = [
        BiancaAlternate(
            seq=1,
            user_id=bia.bcm_alternate_id,
            **{name: getattr(bia, f"bcm_alternate_{name}") for name in ALTERNATE_FIELDS[1:]},
            name=bia.bcm_alternate,
        )
    ]


def alternates_of(bia: BiancaAssessment) -> list[BiancaAlternate]:
    """The BIA's Alternates; for one saved before they were a list (only the bcm_alternate_*
    columns), that one."""
    if bia.alternates:
        return list(bia.alternates)
    if bia.bcm_alternate_id is None and not (bia.bcm_alternate or "").strip():
        return []
    return [
        BiancaAlternate(
            seq=1,
            user_id=bia.bcm_alternate_id,
            user=bia.alternate_user,
            name=bia.bcm_alternate,
            **{name: getattr(bia, f"bcm_alternate_{name}") for name in ALTERNATE_FIELDS[1:]},
        )
    ]


def copied_alternates(bia: BiancaAssessment) -> list[BiancaAlternate]:
    """The Alternates for a renewal: each as the directory has them now; one whose user is no
    longer active is left out."""
    rows = []
    for row in alternates_of(bia):
        if row.user_id is not None and (row.user is None or not row.user.is_active):
            continue
        entry = BiancaAlternate(
            seq=len(rows) + 1,
            user_id=row.user_id,
            **{name: getattr(row, name) for name in ALTERNATE_FIELDS},
        )
        if row.user is not None:
            found = lookups.person_dict(row.user)
            for name in ("name", "nik", "phone", "email"):
                if found[name]:
                    setattr(entry, name, found[name])
        rows.append(entry)
    return rows


def alternate_rows(bia: BiancaAssessment) -> list[dict]:
    """The Alternates for the form: each with its directory user (for the picker), if any."""
    return [
        {
            "user_id": row.user_id,
            **{name: getattr(row, name) for name in ALTERNATE_FIELDS},
            "user": lookups.person_dict(row.user) if row.user is not None else None,
        }
        for row in alternates_of(bia)
    ]


def copy_person(bia: BiancaAssessment, role: str, person: User) -> None:
    """The picked user's name, NIK, phone and email onto the BIA. What the directory has
    replaces whatever was sent (the form shows these read-only, so they come from the directory);
    what it lacks stays as it was (an Excel upload's value). A phone the directory lacks, or one
    no longer active, goes in the additional phone: the one box the form leaves open."""
    found = lookups.person_dict(person)
    for suffix, key in (("", "name"), ("_nik", "nik"), ("_phone", "phone"), ("_email", "email")):
        if found[key]:
            setattr(bia, f"{role}{suffix}", found[key])


def build_function(
    seq: int, item: FunctionIn, cfg=None, linked: set[int] | None = None
) -> BiancaFunction:
    """The function `item` as row `seq`. Looked up from the master (`lookup_master_id`): named
    as the master row; `linked`, the rows the BIA had already (one taken off the lookup since
    stays)."""
    fn = BiancaFunction(seq=seq)
    for name in SCALAR_FUNCTION_FIELDS:
        value = getattr(item, name)
        setattr(fn, name, clean_text(value) if isinstance(value, str) else value)
    if item.lookup_master_id is not None:
        try:
            master = function_master.check_lookup(item.lookup_master_id, linked or set())
        except LookupError as error:
            raise ValidationFailed({f"functions.{seq}.name": str(error)}) from error
        fn.name = master.name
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
    data["lookup"] = function_master.lookup_info(fn)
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
    from . import windows

    return {
        "id": bia.id,
        "ref_no": bia.ref_no,
        "directorate": bia.directorate,
        "sub_directorate": bia.sub_directorate,
        "org_group": bia.org_group,
        "assessment_reason": bia.assessment_reason,
        "edit_until": bia.edit_until.isoformat() if bia.edit_until else None,
        "window_phase": windows.window_phase(bia),
        "status": bia.status,
        "invalid_reason": bia.invalid_reason,
        "cancel_reason": bia.cancel_reason or bia.invalid_reason,
        "needs_update": bool(bia.needs_update),
        "needs_update_reason": bia.needs_update_reason,
        "needs_update_at": bia.needs_update_at.isoformat() + "Z" if bia.needs_update_at else None,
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
        "created_by_id": bia.created_by_id,
        "renewal_of": (
            {"id": bia.renewal_of.id, "ref_no": bia.renewal_of.ref_no} if bia.renewal_of else None
        ),
    }


def manage_row(bia: BiancaAssessment, user: User | None) -> dict:
    """A row of the Manage list: the summary, the reader's role, the renewal date and what is
    next for the draft."""
    from . import renewal

    data = summary(bia)
    data["my_role"] = "owner" if is_owner(bia, user) else "group"
    due = renewal.due_date(bia.renewal_of) if bia.renewal_of is not None else None
    data["due_date"] = due.isoformat() if due else None
    data["next_step"], data["next_tone"] = next_step(bia, due)
    return data


def next_step(bia: BiancaAssessment, due=None) -> tuple[str, str]:
    """What the draft needs next, and how urgent: error, warning or neutral."""
    from . import renewal

    if bia.status == "in_approval":
        return "In approval", "neutral"
    if bia.status == "final":
        return "Final", "neutral"
    if bia.status == "cancelled":
        reason = bia.cancel_reason or bia.invalid_reason or ""
        label = (
            "Cancelled after organization change"
            if reason.startswith("Organization change:") or not reason
            else "Cancelled"
        )
        return label, "neutral"
    if bia.in_revision:
        return "Returned for changes", "error"
    if bia.needs_update:
        return "Need update after organization change", "warning"
    if due is not None:
        days = (due - renewal.today()).days
        if days < 0:
            return f"Renewal overdue by {-days} day{'s' if days != -1 else ''}", "error"
    left = len(completeness.problems(bia))
    if left:
        text = f"{left} to fill in"
        if due is not None and (due - renewal.today()).days <= 30:
            text += f" · due in {(due - renewal.today()).days} days"
        return text, "warning" if due is not None else "neutral"
    return "Ready to submit", "warning"


def _event_rows(bia: BiancaAssessment) -> list[dict]:
    return [
        {
            "id": ev.id,
            "action": ev.action,
            "role": ev.role,
            "role_title": c.ROLE_TITLES.get(ev.role, ev.role) if ev.role else None,
            "actor": ev.actor.display_name if ev.actor else None,
            "note": ev.note,
            "label": activity.LABELS.get(ev.action, ev.action.replace("_", " ").capitalize()),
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
    from . import approval, attachments

    data["org_structure"] = attachments.attachment_dict(bia, attachments.org_structure(bia))
    data["org_structure_versions"] = attachments.versions_list(bia)
    data["signoffs"] = approval.signoff_rows(bia)
    data.update(
        org_changes.unit_timeline(
            (bia.directorate or "", bia.sub_directorate or "", bia.org_group or "")
        )
    )
    data["can_decide"] = approval.can_decide(bia, user)
    data["main_location"] = _location(bia.main_location)
    for role in PEOPLE:
        person = bia.coordinator_user if role == "bcm_coordinator" else bia.alternate_user
        data[f"{role}_user"] = lookups.person_dict(person) if person is not None else None
    data["bcm_alternates"] = alternate_rows(bia)
    data["alt_location"] = _location(bia.alt_location)
    data["total_staff"] = calc.total_staff(staff_counts(bia))
    data["loss_totals"] = totals
    data["loss_alerts"] = [calc.loss_alert(value, cfg) for value in totals]
    data["functions"] = [function_dict(fn, cfg) for fn in bia.functions]
    data["events"] = _event_rows(bia)
    data["problems"] = completeness.problems(bia)
    data["warnings"] = completeness.warnings(bia)
    from . import gaps

    data["gaps"] = gaps.gap_list(bia)
    from .submit import assignments

    data["approval_problems"] = assignments(bia, cfg)[1] if bia.status == "draft" else []
    from . import windows

    win_state = windows.state(bia)
    win_closed = win_state is not None and win_state["phase"] == "closed"
    data["window"] = win_state
    data["can_edit"] = can_edit(bia, user) and not win_closed
    data["can_delete"] = can_edit(bia, user) and not win_closed
    from . import comments, renewal

    data["my_role"] = (
        "owner" if is_owner(bia, user) else ("group" if same_group(bia, user) else None)
    )
    data["comments"] = comments.comment_rows(bia)
    data["can_comment"] = comments.can_comment(bia, user)
    due = renewal.due_date(bia)
    data["renewal_due"] = due.isoformat() if due else None
    data["can_renew"] = renewal.can_start(bia, user, roles)
    renewed_by = db.session.scalar(
        db.select(BiancaAssessment)
        .where(BiancaAssessment.renewal_of_id == bia.id)
        .order_by(BiancaAssessment.id.desc())
        .limit(1)
    )
    data["renewal"] = (
        {"id": renewed_by.id, "ref_no": renewed_by.ref_no, "status": renewed_by.status}
        if renewed_by
        else None
    )
    open_update = (
        renewed_by
        if renewed_by is not None and renewed_by.status in ("draft", "in_approval")
        else None
    )
    data["update_draft"] = (
        {"id": open_update.id, "ref_no": open_update.ref_no, "status": open_update.status}
        if open_update
        else None
    )
    data["can_start_update"] = bool(
        bia.status == "final"
        and bia.needs_update
        and open_update is None
        and renewal.can_start_update(bia, user, roles)
    )
    data["can_manage_need_update"] = bool(
        bia.status in ("draft", "in_approval", "final") and "bianca.approval.manage" in roles
    )
    return data


def _location(row) -> dict | None:
    return lookups.location_dict(row) if row is not None else None
