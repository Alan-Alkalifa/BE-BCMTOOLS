"""Master business function (MoM 10 Dec): the business functions the Groups have put in their
BIAs, for another Group to look up, and Master data > Business functions.

- Every save of a BIA draft (the web, Upload Excel, a renewal) records its functions here:
  `sync` keeps one version per BIA for each function, under the master row of the BIA's Group
  and the function's name. A Group's own row is found again by its name (case and extra spaces
  aside), also by a name an earlier BIA had for it, so a row renamed in Master data keeps its
  versions.
- A function looked up from a master row (`BiancaFunction.lookup_master_id`) gets that row's
  latest content as a start, all of it editable, and the row's name, locked.
- Upload Excel names the functions that are in the master already (`matches`): each can keep
  what the file has, or take the master's content (`use_master`).
- Master data lists the rows, renames one or takes it off the lookup, and shows its versions with
  what changed from one to the next (`report`).
"""

from __future__ import annotations

import re
from collections.abc import Iterable

from ...errors import ValidationFailed
from ...extensions import db
from ...models import (
    BiancaAssessment,
    BiancaFunction,
    BiancaFunctionMaster,
    BiancaFunctionMasterEvent,
    BiancaFunctionVersion,
    User,
)
from ...models.bianca import constants as c
from ...services.sanitize import clean_text
from . import period

# What a version keeps: the function as a BIA sends it (FunctionIn), without what the app works
# out or the link to a master row.
COMPUTED = {"id", "seq", "category", "within_suggested_mtd", "lookup_master_id", "lookup"}
COMPUTED_IT = {"daat_hours", "daat_warnings", "rpo_code"}


def name_key(name: str | None) -> str:
    """The name as the master compares it: no case, no extra spaces."""
    return re.sub(r"\s+", " ", name or "").strip().casefold()


def snapshot(fn: BiancaFunction) -> dict:
    from . import assessments

    data = assessments.function_dict(fn)
    out = {key: value for key, value in data.items() if key not in COMPUTED}
    out["it_dependencies"] = [
        {key: value for key, value in row.items() if key not in COMPUTED_IT}
        for row in data["it_dependencies"]
    ]
    return out


def _period(bia: BiancaAssessment) -> str:
    return period.label(period.day_of(bia))


def _find(org_group: str, key: str) -> BiancaFunctionMaster | None:
    """The Group's row for the name: by its name, else by the name a BIA had for it."""
    with db.session.no_autoflush:
        found = db.session.scalar(
            db.select(BiancaFunctionMaster).where(
                BiancaFunctionMaster.org_group == org_group, BiancaFunctionMaster.name_key == key
            )
        )
        if found is not None:
            return found
        return db.session.scalar(
            db.select(BiancaFunctionMaster)
            .join(BiancaFunctionVersion)
            .where(
                BiancaFunctionMaster.org_group == org_group, BiancaFunctionVersion.name_key == key
            )
            .order_by(BiancaFunctionVersion.updated_at.desc(), BiancaFunctionVersion.id.desc())
            .limit(1)
        )


def sync(bia: BiancaAssessment) -> None:
    """Record the BIA's functions in the master: one version each for this BIA (made, or
    brought up to date), and none left for a function the BIA no longer has."""
    if bia.id is None:
        db.session.flush()
    kept: set[int] = set()
    if bia.org_group:
        label = _period(bia)
        for fn in bia.functions:
            key = name_key(fn.name)
            if not key:
                continue
            content = snapshot(fn)
            master = _find(bia.org_group, key)
            with db.session.no_autoflush:
                if master is None:
                    master = BiancaFunctionMaster(
                        org_group=bia.org_group, name=fn.name, name_key=key
                    )
                    db.session.add(master)
                master.directorate, master.sub_directorate = bia.directorate, bia.sub_directorate
                version = next(
                    (row for row in master.versions if row.assessment_id == bia.id), None
                )
                if version is None:
                    version = BiancaFunctionVersion(assessment_id=bia.id, content=content)
                    master.versions.append(version)
                version.name, version.name_key = fn.name, key
                version.period = label
                version.content = content
            db.session.flush()
            kept.add(version.id)
    stale = db.session.scalars(
        db.select(BiancaFunctionVersion).where(
            BiancaFunctionVersion.assessment_id == bia.id,
            BiancaFunctionVersion.id.not_in(kept or {0}),
        )
    ).all()
    masters = {row.master_id for row in stale}
    for row in stale:
        db.session.delete(row)
    db.session.flush()
    prune(masters)


def prune(master_ids: Iterable[int] | None = None) -> int:
    """Delete master rows no BIA has any more (all of them when `master_ids` is None)."""
    query = db.select(BiancaFunctionMaster).where(~BiancaFunctionMaster.versions.any())
    if master_ids is not None:
        ids = list(master_ids)
        if not ids:
            return 0
        query = query.where(BiancaFunctionMaster.id.in_(ids))
    rows = db.session.scalars(query).all()
    if rows:  # a function looked up from a row that is gone is typed from now on
        db.session.execute(
            db.update(BiancaFunction)
            .where(BiancaFunction.lookup_master_id.in_([row.id for row in rows]))
            .values(lookup_master_id=None)
        )
    for row in rows:
        db.session.expire(row, ["versions"])  # a loaded list may still hold the deleted ones
        db.session.delete(row)
    db.session.flush()
    return len(rows)


def forget(bia: BiancaAssessment) -> None:
    """A BIA about to be deleted: its versions go, and the rows only it had."""
    rows = db.session.scalars(
        db.select(BiancaFunctionVersion).where(BiancaFunctionVersion.assessment_id == bia.id)
    ).all()
    masters = {row.master_id for row in rows}
    for row in rows:
        db.session.delete(row)
    db.session.flush()
    prune(masters)


def sync_all() -> dict:
    """Record every BIA's functions (`flask bianca sync-function-master`, `fill_once`)."""
    count = 0
    for bia in db.session.scalars(db.select(BiancaAssessment).order_by(BiancaAssessment.id)):
        sync(bia)
        count += 1
    removed = prune()
    total = db.session.scalar(db.select(db.func.count(BiancaFunctionMaster.id)))
    return {"assessments": count, "masters": total, "removed": removed}


def fill_once() -> None:
    """The master's first fill: the BIAs made before it existed (the first read, as Master MTD
    fills itself), committed at once. Nothing to do once it holds a row or there is no BIA."""
    if db.session.scalar(db.select(BiancaFunctionMaster.id).limit(1)) is not None:
        return
    if db.session.scalar(db.select(BiancaAssessment.id).limit(1)) is None:
        return
    sync_all()
    db.session.commit()


# --- The latest version and the lookup ---------------------------------------------------


def latest(master: BiancaFunctionMaster, exclude_assessment: int | None = None):
    rows = [row for row in master.versions if row.assessment_id != exclude_assessment]
    return max(rows, key=lambda row: (row.updated_at or row.created_at, row.id), default=None)


def _org(master: BiancaFunctionMaster) -> dict:
    return {
        "directorate": master.directorate,
        "sub_directorate": master.sub_directorate,
        "org_group": master.org_group,
    }


def _version_row(row: BiancaFunctionVersion) -> dict:
    bia = row.assessment
    return {
        "id": row.id,
        "name": row.name,
        "period": row.period,
        "assessment_id": row.assessment_id,
        "ref_no": bia.ref_no if bia else None,
        "status": bia.status if bia else None,
        "updated_at": _iso(row.updated_at or row.created_at),
    }


def _iso(value):
    return value.isoformat() + "Z" if value else None


def lookup_row(master: BiancaFunctionMaster, exclude_assessment: int | None = None) -> dict:
    version = latest(master, exclude_assessment)
    return {
        "id": master.id,
        "name": master.name,
        **_org(master),
        "is_active": master.is_active,
        "latest": _version_row(version) if version else None,
    }


def _in_a_bia(exclude_assessment: int | None = None):
    """A row some BIA still has (other than `exclude_assessment`): a row whose BIAs were all
    deleted (a demo reset, say) is left out until `prune` removes it."""
    if exclude_assessment is None:
        return BiancaFunctionMaster.versions.any()
    return BiancaFunctionMaster.versions.any(
        BiancaFunctionVersion.assessment_id != exclude_assessment
    )


def search(
    q: str | None, exclude_assessment: int | None = None, limit: int = 30
) -> list[dict]:  # fmt: skip
    """Active rows to look up, matching `q` in the name or the Group; `exclude_assessment`: the
    BIA asking, whose own functions are no lookup for it."""
    query = db.select(BiancaFunctionMaster).where(
        BiancaFunctionMaster.is_active.is_(True), _in_a_bia(exclude_assessment)
    )
    for word in (q or "").split():
        like = f"%{word}%"
        query = query.where(
            db.or_(
                BiancaFunctionMaster.name.ilike(like),
                BiancaFunctionMaster.org_group.ilike(like),
                BiancaFunctionMaster.directorate.ilike(like),
            )
        )
    rows = db.session.scalars(
        query.order_by(BiancaFunctionMaster.name, BiancaFunctionMaster.org_group).limit(limit)
    ).all()
    return [lookup_row(row, exclude_assessment) for row in rows]


def content(master: BiancaFunctionMaster, exclude_assessment: int | None = None) -> dict | None:
    """What a function looked up from `master` starts with: its latest version, named as the
    master row."""
    version = latest(master, exclude_assessment)
    if version is None:
        return None
    data = dict(version.content)
    data["name"] = master.name
    data["lookup_master_id"] = master.id
    return data


def get(master_id: int) -> BiancaFunctionMaster | None:
    return db.session.get(BiancaFunctionMaster, master_id)


def check_lookup(master_id: int, linked_before: set[int]) -> BiancaFunctionMaster:
    """The row a saved function is looked up from: it must exist, and be active unless the BIA
    had it already."""
    master = get(master_id)
    if master is None:
        raise LookupError("The business function isn't in the master any more.")
    if not master.is_active and master_id not in linked_before:
        raise LookupError("This business function is no longer in the master lookup.")
    return master


def lookup_info(fn: BiancaFunction) -> dict | None:
    master = fn.lookup_master
    if master is None:
        return None
    return {"id": master.id, "name": master.name, **_org(master)}


# --- Upload Excel -------------------------------------------------------------------------


def matches(
    names: list[str], exclude_assessment: int | None = None
) -> list[dict]:  # fmt: skip
    """The functions of an uploaded file already in the master (by name, case and extra spaces
    aside): for each, the rows it matches (`seq` counts from 1, as the file's functions)."""
    keys = {name_key(name) for name in names if name_key(name)}
    if not keys:
        return []
    query = db.select(BiancaFunctionMaster).where(
        BiancaFunctionMaster.is_active.is_(True),
        BiancaFunctionMaster.name_key.in_(keys),
        _in_a_bia(exclude_assessment),
    )
    by_key: dict[str, list[BiancaFunctionMaster]] = {}
    for row in db.session.scalars(query.order_by(BiancaFunctionMaster.org_group)):
        by_key.setdefault(row.name_key, []).append(row)
    out = []
    for seq, name in enumerate(names, 1):
        found = by_key.get(name_key(name))
        if found:
            out.append(
                {
                    "seq": seq,
                    "name": name,
                    "matches": [lookup_row(row, exclude_assessment) for row in found],
                }
            )
    return out


def use_master(bia: BiancaAssessment, choices: dict[int, int]) -> None:
    """Upload Excel: the functions (by `seq`) that take a master row's content in place of the
    file's, looked up from it."""
    from ...schemas.bianca.assessment import FunctionIn
    from . import assessments

    if not choices:
        return
    cfg = assessments.config.load(bia)
    by_seq = {fn.seq: fn for fn in bia.functions}
    errors: dict[str, str] = {}
    for seq, master_id in choices.items():
        fn = by_seq.get(seq)
        master = get(master_id)
        data = content(master, bia.id) if master is not None and master.is_active else None
        if fn is None or data is None:
            errors[f"functions.{seq}.lookup_master_id"] = (
                "That business function isn't in the master lookup."
            )
            continue
        fresh = assessments.build_function(seq, FunctionIn.model_validate(data), cfg)
        bia.functions.remove(fn)
        db.session.flush()  # free the (assessment, seq) slot first
        bia.functions.append(fresh)
    if errors:
        raise ValidationFailed(errors)
    db.session.flush()
    sync(bia)


# --- Master data > Business functions -----------------------------------------------------


def admin_query(q: str | None, active: str | None, directorate: str | None):
    query = db.select(BiancaFunctionMaster).where(_in_a_bia())
    if active in {"1", "0"}:
        query = query.where(BiancaFunctionMaster.is_active.is_(active == "1"))
    if directorate:
        query = query.where(BiancaFunctionMaster.directorate == directorate)
    for word in (q or "").split():
        like = f"%{word}%"
        query = query.where(
            db.or_(
                BiancaFunctionMaster.name.ilike(like),
                BiancaFunctionMaster.org_group.ilike(like),
                BiancaFunctionMaster.sub_directorate.ilike(like),
            )
        )
    return query.order_by(BiancaFunctionMaster.name, BiancaFunctionMaster.org_group)


def used_by(master_ids: list[int]) -> dict[int, int]:
    """How many functions of the BIAs are looked up from each row."""
    if not master_ids:
        return {}
    rows = db.session.execute(
        db.select(BiancaFunction.lookup_master_id, db.func.count(BiancaFunction.id))
        .where(BiancaFunction.lookup_master_id.in_(master_ids))
        .group_by(BiancaFunction.lookup_master_id)
    )
    return {master_id: count for master_id, count in rows}


def admin_row(master: BiancaFunctionMaster, used: int = 0) -> dict:
    version = latest(master)
    return {
        "id": master.id,
        "name": master.name,
        **_org(master),
        "is_active": master.is_active,
        "versions": len(master.versions),
        "used_by": used,
        "latest": _version_row(version) if version else None,
    }


def detail(master: BiancaFunctionMaster) -> dict:
    return {
        **admin_row(master, used_by([master.id]).get(master.id, 0)),
        "report": report(master),
        "events": [
            {
                "kind": event.kind,
                "old_value": event.old_value,
                "new_value": event.new_value,
                "by": event.by.name if event.by else None,
                "at": _iso(event.at),
            }
            for event in master.events
        ],
    }


def rename(master: BiancaFunctionMaster, name: str, actor: User | None) -> None:
    from ..admin import audit

    name = clean_text(name) or ""
    key = name_key(name)
    if not key:
        raise ValidationFailed({"name": "Name of business function is required."})
    if key == master.name_key and name == master.name:
        return
    clash = db.session.scalar(
        db.select(BiancaFunctionMaster).where(
            BiancaFunctionMaster.org_group == master.org_group,
            BiancaFunctionMaster.name_key == key,
            BiancaFunctionMaster.id != master.id,
        )
    )
    if clash is not None:
        raise ValidationFailed(
            {"name": f"{master.org_group} has a business function named {clash.name} already."}
        )
    master.events.append(
        BiancaFunctionMasterEvent(
            kind="renamed", old_value=master.name, new_value=name, by_id=actor.id if actor else None
        )
    )
    audit.record(
        "masterdata.business_function.renamed",
        actor,
        target=master,
        detail={"from": master.name, "to": name, "org_group": master.org_group},
    )
    master.name, master.name_key = name, key
    master.updated_by_id = actor.id if actor else None


def set_active(master: BiancaFunctionMaster, active: bool, actor: User | None) -> None:
    from ..admin import audit

    if master.is_active == active:
        return
    kind = "reactivated" if active else "deactivated"
    master.events.append(BiancaFunctionMasterEvent(kind=kind, by_id=actor.id if actor else None))
    audit.record(
        f"masterdata.business_function.{kind}",
        actor,
        target=master,
        detail={"name": master.name, "org_group": master.org_group},
    )
    master.is_active = active
    master.updated_by_id = actor.id if actor else None


# --- What changed from one version to the next ---------------------------------------------

FIELD_LABELS = {
    "suggested_mtd": ("Part 1", "Suggested MTD"),
    "expected_mtd": ("Part 2a", "Expected MTD"),
    "planned_capacity": ("Part 2b", "Planned capacity"),
    "total_staff": ("Part 3", "Total staff"),
    "staff_required": ("Part 3", "Staff required"),
    "recovery_level": ("Part 3", "Recovery level"),
    "prioritization_strategy": ("Part 3", "Prioritization strategy"),
    "outstanding_strategy": ("Part 3", "Outstanding work strategy"),
    "alt_site_strategy": ("Part 3", "Alternate site strategy"),
    "seats_current": ("Part 3", "Seats (current)"),
    "seats_required": ("Part 3", "Seats (required)"),
    "res_pc": ("Part 3", "PC"),
    "res_phone": ("Part 3", "Phone"),
    "res_fax": ("Part 3", "Fax"),
    "res_copier": ("Part 3", "Copier"),
    "res_others": ("Part 3", "Other resources"),
    "vital_record": ("Part 3", "Vital record"),
    "vital_record_location": ("Part 3", "Vital record location"),
    "description": ("Part 4", "Description"),
    "frequency": ("Part 4", "Frequency"),
    "critical_timings": ("Part 4", "Critical timings"),
    "critical_activity": ("Part 4", "Critical activity"),
}
PERIOD_FIELDS = {
    "loss": "Cumulative financial loss (IDR)",
    "regulatory_scores": "Regulatory impact (A)",
    "customer_scores": "Customer service impact (B)",
}
IT_LABELS = {
    "application_name": "Application",
    "rto": "RTO",
    "rpo": "RPO",
    "workaround": "Workaround",
    "backlog_hours": "Backlog (hours)",
    "system_usage": "System usage",
    "gaps": "Workaround critical gaps",
}
SIDE_LABELS = {
    "name": "name",
    "capacity": "capacity",
    "mtd": "MTD",
    "sla": "SLA",
    "outsourced": "outsourced",
    "material": "material",
    "justification": "justification",
}


def _show(value) -> str | None:
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        return "Yes" if value else "No"
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    if isinstance(value, int):
        return f"{value:,}"
    return str(value)


def flatten(data: dict) -> dict[tuple[str, str], str | None]:
    """The version's content as (part, field) -> shown value, in the workbook's order."""
    out: dict[tuple[str, str], str | None] = {("Part 1", "Name"): _show(data.get("name"))}
    for field, title in PERIOD_FIELDS.items():
        values = list(data.get(field) or [])
        for index, label in enumerate(c.PERIODS):
            value = values[index] if index < len(values) else None
            out[("Part 1", f"{title} · {label}")] = _show(value)
    for field, (part, title) in FIELD_LABELS.items():
        if part == "Part 2b":
            continue
        out[(part, title)] = _show(data.get(field))
    for index, row in enumerate(data.get("it_dependencies") or [], 1):
        for field, title in IT_LABELS.items():
            out[("Part 2a", f"IT system {index} · {title}")] = _show(row.get(field))
    out[("Part 2b", "Planned capacity")] = _show(data.get("planned_capacity"))
    for index, row in enumerate(data.get("dependencies") or [], 1):
        for side, word in (("up", "Upstream"), ("down", "Downstream")):
            for field, title in SIDE_LABELS.items():
                out[("Part 2b", f"Dependency {index} · {word} {title}")] = _show(
                    row.get(f"{side}_{field}")
                )
    order = {"Part 1": 1, "Part 2a": 2, "Part 2b": 3, "Part 3": 4, "Part 4": 5}
    return dict(sorted(out.items(), key=lambda item: order[item[0][0]]))


def changes(before: dict | None, after: dict) -> list[dict]:
    old = flatten(before) if before is not None else {}
    new = flatten(after)
    out = []
    for key in list(new) + [key for key in old if key not in new]:
        was, now = old.get(key), new.get(key)
        if was != now and (was is not None or now is not None):
            out.append({"part": key[0], "field": key[1], "before": was, "after": now})
    return out


def report(master: BiancaFunctionMaster) -> list[dict]:
    """The versions, oldest first, each with what changed from the one before."""
    rows = sorted(master.versions, key=lambda row: (row.created_at, row.id))
    out = []
    before = None
    for row in rows:
        out.append(
            {
                **_version_row(row),
                "first": before is None,
                "changes": [] if before is None else changes(before, row.content),
            }
        )
        before = row.content
    return out


__all__ = [
    "check_lookup",
    "content",
    "detail",
    "matches",
    "name_key",
    "prune",
    "rename",
    "report",
    "search",
    "set_active",
    "sync",
    "sync_all",
    "use_master",
]
