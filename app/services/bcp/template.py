"""BCP > Manage: the template ver.23 tabs (Rencana 5, D74-D79).

What a new BCP gets from its BIA and the configuration (`fill_defaults`): the main and alternate
locations, the recovery order (shortest MTD first), the RTF lead and alternate (the BIA's
coordinators), the minimum staff per function, the default internal and emergency contacts, the
BIA's outsourced parties, the needs and checklist items, and the first history row. A BCP made
before these tabs is filled by the coordinator's button (`fill`, D77), never on its own.
"""

from __future__ import annotations

import math

from werkzeug.exceptions import Conflict, Forbidden, NotFound

from ...errors import ValidationFailed
from ...extensions import db
from ...models import (
    BcpContact,
    BcpEvent,
    BcpFunction,
    BcpHistory,
    BcpPerson,
    BcpPlan,
    BcpReadinessItem,
    BiancaAssessment,
    RaLocation,
    User,
)
from ..admin import audit
from ..scca.workdays import local_today
from . import config, plans, sections

SECTIONS = ("locations", "recovery", "teams", "staff", "contacts", "readiness", "document")
UNIT_LOCATION_KEYS = ("phone", "ext", "fax")


def _site(location_id, floor, mode) -> dict:
    site = db.session.get(RaLocation, location_id) if location_id else None
    return {
        "location_id": location_id,
        "building": site.name if site else "",
        "address": (site.address or "") if site else "",
        "floor_room": floor or "",
        "mode": mode,
    }


def location_values(bia: BiancaAssessment) -> dict:
    """The BIA's part of the locations (Bab 3): building, address, floor and mode."""
    return {
        "main": _site(bia.main_location_id, bia.main_floor, bia.main_location_mode),
        "alt": _site(bia.alt_location_id, bia.alt_floor, bia.alt_location_mode),
    }


def _empty_site() -> dict:
    return {"location_id": None, "building": "", "address": "", "floor_room": "", "mode": None}


def _person(user: User, team: str, role: str | None, seq: int) -> BcpPerson:
    phones = user.business_phones or []
    return BcpPerson(
        seq=seq,
        team=team,
        crisis_role=role,
        user_id=user.id,
        name=user.display_name or user.email,
        position=user.job_title or "",
        phone_mobile=user.mobile_phone or "",
        phone_office=phones[0] if phones else "",
    )


def _critical(plan: BcpPlan, payload: dict) -> list:
    categories = payload["scope"]["workaround_categories"]
    return [fn for fn in plan.functions if fn.in_bia and fn.category in categories]


def outsourced(bia: BiancaAssessment | None) -> list[str]:
    names: list[str] = []
    for fn in bia.functions if bia else []:
        for dep in fn.dependencies:
            for name, flag in (
                (dep.up_name, dep.up_outsourced),
                (dep.down_name, dep.down_outsourced),
            ):
                if name and (flag or "").strip().lower() == "yes" and name not in names:
                    names.append(name.strip())
    return names


def _applications(plan: BcpPlan) -> str:
    names: list[str] = []
    for fn in plan.functions:
        for app in fn.apps or []:
            if app.get("name") and app["name"] not in names:
                names.append(app["name"])
    return ", ".join(names)


# Kondisi 2 (template ver.23): the systems each business function runs on. Other System (B)
# starts with the function's applications in the BIA; the coordinator moves the core one to
# Core System (A), which stays to type (decided 8 Dec 2026).
SYSTEMS_CONDITION, OTHER_SYSTEM = "k2_system_network", "other_system"
NO_APPLICATION = {"", "na", "n/a", "-"}


def application_names(fn: BcpFunction) -> list[str]:
    """The function's applications as the BIA lists them, without the "NA" placeholder."""
    names: list[str] = []
    for app in fn.apps or []:
        name = (app.get("name") or "").strip()
        if name.casefold() not in NO_APPLICATION and name not in names:
            names.append(name)
    return names


def prefill_systems(functions: list[BcpFunction], payload: dict) -> bool:
    """Fill an empty Other System (B) of Kondisi 2 with each function's BIA applications, when
    the configuration has that condition and column active. Returns whether anything was filled."""
    condition = next(
        (
            c
            for c in payload["workaround"]["conditions"]
            if c["code"] == SYSTEMS_CONDITION and c.get("active", True)
        ),
        None,
    )
    columns = (condition or {}).get("columns") or []
    if not any(col["code"] == OTHER_SYSTEM and col.get("active", True) for col in columns):
        return False
    filled = False
    for fn in functions:
        names = application_names(fn)
        current = dict((fn.fields or {}).get(SYSTEMS_CONDITION) or {})
        if not names or (current.get(OTHER_SYSTEM) or "").strip():
            continue
        # A new dict, so the JSON column sees the change.
        fn.fields = {
            **(fn.fields or {}),
            SYSTEMS_CONDITION: {**current, OTHER_SYSTEM: ", ".join(names)},
        }
        filled = True
    return filled


def fill_defaults(
    plan: BcpPlan, bia: BiancaAssessment | None, payload: dict, actor: User, *, only_empty: bool
) -> list[str]:
    """Fill the template sections from the BIA and the configuration (desain §4). With
    `only_empty`, a section that has anything is left as it is. Returns the sections filled."""
    filled = []
    if not (only_empty and plan.locations):
        sites = location_values(bia) if bia else {"main": _empty_site(), "alt": _empty_site()}
        for site in sites.values():
            site.update(dict.fromkeys(UNIT_LOCATION_KEYS, ""))
        plan.locations = {
            **sites,
            "assembly_note_main": "",
            "assembly_note_alt": "",
            "layout_note": "",
        }
        filled.append("locations")
    critical = _critical(plan, payload)
    if not (only_empty and any(fn.recovery_order for fn in critical)):
        ordered = sorted(
            critical,
            key=lambda fn: (float(fn.mtd_hours) if fn.mtd_hours is not None else math.inf, fn.seq),
        )
        for index, fn in enumerate(ordered, 1):
            fn.recovery_priority = fn.recovery_order = index
            fn.recovery_unit = plan.org_group or ""
        filled.append("recovery")
    if not (only_empty and any(p.team == "rtf" for p in plan.people)):
        seq = len(plan.people)
        for role, user_id in (("lead", plan.coordinator_id), ("alternate", plan.alternate_id)):
            user = db.session.get(User, user_id) if user_id else None
            if user is not None:
                seq += 1
                plan.people.append(_person(user, "rtf", role, seq))
        filled.append("teams")
    if not (only_empty and any(fn.min_staff is not None for fn in plan.functions)):
        for fn in plan.functions:
            fn.min_staff = fn.staff_required
        filled.append("staff")
    kinds = {c.kind for c in plan.contacts}
    if not (only_empty and {"internal", "emergency"} <= kinds):
        # Per kind: a sync may already have added the BIA's outsourced parties.
        contacts = payload.get("contacts") or {}
        keep = kinds if only_empty else set()
        rows = [
            BcpContact(
                kind="internal",
                name=c["name"],
                organization=c.get("organization", ""),
                service=c.get("service", ""),
                phone_mobile=c.get("phone_mobile", ""),
                phone_office=c.get("phone_office", ""),
                email=c.get("email", ""),
                source="config",
            )
            for c in contacts.get("internal", [])
            if "internal" not in keep
        ]
        if "external" not in keep:
            rows += [
                BcpContact(kind="external", name=name, source="bia") for name in outsourced(bia)
            ]
        rows += [
            BcpContact(
                kind="emergency",
                name=c["name"],
                phone_office=c.get("phone", ""),
                fax=c.get("fax", ""),
                source="config",
            )
            for c in contacts.get("emergency", [])
            if "emergency" not in keep
        ]
        for seq, row in enumerate(rows, len(plan.contacts) + 1):
            row.seq = seq
            plan.contacts.append(row)
        filled.append("contacts")
    if not (only_empty and plan.readiness):
        contacts = payload.get("contacts") or {}
        apps = _applications(plan)
        rows = [
            BcpReadinessItem(
                kind="need",
                category=c["code"],
                item=c["label"],
                note=apps if c["code"] == "applications" and apps else c.get("example", ""),
                quantity="",
                source="config",
            )
            for c in contacts.get("needs_categories", [])
        ]
        rows += [
            BcpReadinessItem(kind="checklist", category=c["code"], item=c["label"], source="config")
            for c in contacts.get("checklist", [])
        ]
        for seq, row in enumerate(rows, 1):
            row.seq = seq
            plan.readiness.append(row)
        filled.append("readiness")
    if prefill_systems(list(plan.functions), payload):
        filled.append(SYSTEMS_CONDITION)
    if not (only_empty and _has_first_version(plan)):
        # The first row of the cover's history, before any row a sync added.
        for row in plan.history:
            row.seq += 1
        plan.history.append(
            BcpHistory(
                seq=1,
                version_label=f"{plan.doc_version or 1}.0",
                date=local_today(),
                changed_sections="Dokumen baru",
                revised_by=actor.display_name or actor.email,
            )
        )
        if plan.proposal is None:
            plan.proposal = {"rational": "", "changes": []}
        filled.append("document")
    return filled


# The cover's history row a sync adds; it is not the document's own first version.
SYNCED_FROM = "Synced from "


def _has_first_version(plan: BcpPlan) -> bool:
    """The history has a row of the document's own (the template's "Dokumen baru" or whatever the
    coordinator saved on the Document tab). Labels are free text, so they can't tell; a history
    holding only the rows a sync added still lacks its first version."""
    return any(not row.changed_sections.startswith(SYNCED_FROM) for row in plan.history)


def needs_fill(plan: BcpPlan) -> bool:
    """A draft made before the template tabs (D77): a section is still empty."""
    if plan.status != "draft":
        return False
    return not (
        plan.locations
        and any(p.team == "rtf" for p in plan.people)
        and {"internal", "emergency"} <= {c.kind for c in plan.contacts}
        and plan.readiness
        and _has_first_version(plan)
        and _staff_filled(plan)
    )


def _staff_filled(plan: BcpPlan) -> bool:
    """The minimum staff comes from the BIA's staff required. A BIA without it leaves nothing to
    fill, so the BCP is not taken for one made before the template tabs (the Staff tab still
    asks for the minimum before Submit)."""
    return any(fn.min_staff is not None for fn in plan.functions) or all(
        fn.staff_required is None for fn in plan.functions
    )


def fill(plan: BcpPlan, revision: int, actor: User) -> BcpPlan:
    """The coordinator's Fill from BIA and configuration (D77): only what is empty."""
    if refusal := plans.edit_refusal(plan, actor):
        raise Forbidden(refusal)
    if plan.revision != revision:
        raise Conflict("This BCP changed. Reload it before continuing.")
    payload = config.load(plan.config_version_id).payload
    bia = plans.bia_of(plan)
    # A BCP made before the template tabs never copied the BIA's staff required.
    staff = {fn.id: fn.staff_required for fn in bia.functions} if bia else {}
    for fn in plan.functions:
        if fn.staff_required is None and fn.source_function_id in staff:
            fn.staff_required = staff[fn.source_function_id]
    filled = fill_defaults(plan, bia, payload, actor, only_empty=True)
    plan.revision += 1
    plan.updated_by_id = actor.id
    plan.events.append(
        BcpEvent(action="template_filled", actor_id=actor.id, detail={"sections": filled})
    )
    audit.record(
        "bcp.template_filled",
        actor,
        target=plan,
        detail={"ref_no": plan.ref_no, "sections": filled},
    )
    db.session.commit()
    return plan


# --- Saving a tab (Task 2) ------------------------------------------------------------------------


def _people(rows, team: str, start: int) -> list[BcpPerson]:
    return [
        BcpPerson(
            seq=start + index,
            team=team,
            crisis_role=row.crisis_role if team in ("imt", "rtf") else None,
            user_id=row.user_id,
            name=row.name,
            position=row.position,
            phone_mobile=row.phone_mobile,
            phone_office=row.phone_office,
        )
        for index, row in enumerate(rows, 1)
    ]


def _check_users(rows, prefix: str) -> None:
    for index, row in enumerate(rows):
        if row.user_id is not None and db.session.get(User, row.user_id) is None:
            raise ValidationFailed({f"{prefix}.{index}.user_id": "Pick an existing user."})


def _functions(plan: BcpPlan, rows, prefix: str) -> dict:
    by_id = {fn.id: fn for fn in plan.functions}
    for index, row in enumerate(rows):
        if row.function_id not in by_id:
            raise ValidationFailed(
                {f"{prefix}.{index}.function_id": "Not a business function of this BCP."}
            )
    return by_id


def _replace(collection: list, keep, rows: list) -> None:
    for old in [row for row in collection if not keep(row)]:
        collection.remove(old)
    db.session.flush()
    collection.extend(rows)


# A building the BIA picked from the master: its name and address stay as the BIA has them
# (changed in the BIA, then Review and sync), so the BCP never names another building (decided
# 8 Dec 2026). A site typed by hand (Hyspace without a site) keeps what the form sends.
FROM_MASTER = ("building", "address")


def _saved_site(old: dict, sent) -> dict:
    site = {**sent.model_dump(), "location_id": old.get("location_id"), "mode": old.get("mode")}
    if old.get("location_id"):
        site.update({key: old.get(key, "") for key in FROM_MASTER})
    return site


def save_section(plan: BcpPlan, section: str, body, actor: User) -> BcpPlan:
    """Save one template tab: lists are replaced in the order sent (desain §7)."""
    if section not in SECTIONS:
        raise NotFound()
    sections._editable(plan, body.revision, actor)
    if section == "locations":
        old = plan.locations or {}
        # The site and its mode come from the BIA, never from the form: the mode decides what
        # the tab must have (Work From Home needs no building or images, D88).
        plan.locations = {
            **{
                which: _saved_site(old.get(which) or {}, getattr(body, which))
                for which in ("main", "alt")
            },
            "assembly_note_main": body.assembly_note_main,
            "assembly_note_alt": body.assembly_note_alt,
            "layout_note": body.layout_note,
        }
    elif section == "recovery":
        by_id = _functions(plan, body.rows, "rows")
        for row in body.rows:
            fn = by_id[row.function_id]
            fn.recovery_priority, fn.recovery_order = row.recovery_priority, row.recovery_order
            fn.recovery_unit = row.recovery_unit
    elif section == "teams":
        roles = (config.load(plan.config_version_id).payload.get("crisis_teams")) or {}
        for team in ("imt", "rtf"):
            codes = {role["code"] for role in roles.get(team, [])}
            rows = getattr(body, team)
            for index, row in enumerate(rows):
                if row.crisis_role not in codes:
                    raise ValidationFailed(
                        {f"{team}.{index}.crisis_role": "Not a crisis role of this team."}
                    )
            _check_users(rows, team)
        people = _people(body.imt, "imt", 1) + _people(body.rtf, "rtf", len(body.imt) + 1)
        _replace(plan.people, lambda p: p.team not in ("imt", "rtf"), people)
        plan.escalation = {
            "director": body.director.model_dump(),
            "cct_head": body.cct_head.model_dump(),
        }
    elif section == "staff":
        _check_users(body.alt, "alt")
        _check_users(body.main, "main")
        by_id = _functions(plan, body.functions, "functions")
        people = _people(body.alt, "staff_alt", 101) + _people(body.main, "staff_main", 201)
        _replace(plan.people, lambda p: p.team not in ("staff_alt", "staff_main"), people)
        for row in body.functions:
            fn = by_id[row.function_id]
            fn.min_staff, fn.skills, fn.staff_note = row.min_staff, row.skills, row.staff_note
    elif section == "contacts":
        rows = [
            BcpContact(seq=seq, kind=kind, **row.model_dump())
            for seq, (kind, row) in enumerate(
                [("internal", r) for r in body.internal]
                + [("external", r) for r in body.external]
                + [("emergency", r) for r in body.emergency],
                1,
            )
        ]
        _replace(plan.contacts, lambda _row: False, rows)
    elif section == "readiness":
        rows = [
            BcpReadinessItem(seq=seq, kind=kind, **row.model_dump())
            for seq, (kind, row) in enumerate(
                [("need", r) for r in body.needs] + [("checklist", r) for r in body.checklist], 1
            )
        ]
        _replace(plan.readiness, lambda _row: False, rows)
    else:
        rows = [BcpHistory(seq=seq, **row.model_dump()) for seq, row in enumerate(body.history, 1)]
        _replace(plan.history, lambda _row: False, rows)
        plan.proposal = {
            "rational": body.rational,
            "changes": [change.model_dump() for change in body.changes],
        }
    return sections._saved(plan, actor, section)
