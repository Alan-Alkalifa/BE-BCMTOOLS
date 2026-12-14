"""What a BCP still misses before it can be submitted, per tab: the Summary BIA (the BCP name and
the signers) and each active workaround condition of its configuration version (at least one
procedure; for a condition with extra fields, every active field of every business critical
function, as the production BCP marks them mandatory)."""

from __future__ import annotations

from typing import TypedDict

from ...models import BcpPlan
from . import copy, signers, ui_names


class Missing(TypedDict):
    """One thing a tab still misses. `field` names the input it is about, so the record can mark
    that input and take the coordinator to it. A row with several empty columns points at the
    first; the record marks every empty one of that row. The keys, by tab:

    - summary: `summary.name`, `signer.<step code>`
    - a condition: `condition.<code>.procedures`, `condition.<code>.<function id>.<column>`
    - locations: `locations.<main|alt>.<building|address>`, `image.<purpose>`
    - recovery: `recovery.<function id>.<recovery_priority|recovery_order|recovery_unit>`
    - teams: `person.<id>.<column>`, `teams.<team>.<role>`, `escalation.<director|cct_head>`
    - staff: `staff.staff_alt`, `staff.<function id>.<min_staff|skills>`
    - contacts: `contacts.<internal|emergency|external>`
    - readiness: `readiness.<needs|checklist>`, `readiness.<need id>.note`
    - document: `document.<history|rational|changes>`

    None when no single input is to blame."""

    text: str
    field: str | None


def missing(plan: BcpPlan, payload: dict) -> dict[str, list[str]]:
    """The texts of `missing_items`: what Submit refuses on, per tab."""
    return texts(missing_items(plan, payload))


def texts(items: dict[str, list[Missing]]) -> dict[str, list[str]]:
    return {tab: [item["text"] for item in found] for tab, found in items.items()}


def missing_items(plan: BcpPlan, payload: dict) -> dict[str, list[Missing]]:
    """What a BCP still misses, per tab, each with the input it is about when there is one."""
    result = _summary_and_conditions(plan, payload)
    result.update(template_items(plan, payload))
    return result


def _item(text: str, field: str | None = None) -> Missing:
    return {"text": text, "field": field}


def _first_empty(prefix: str, *columns: tuple[str, object]) -> str:
    """The key of the first empty column of a row (`prefix.column`)."""
    empty = [name for name, value in columns if not str(value or "").strip()]
    return f"{prefix}.{(empty or [columns[0][0]])[0]}"


def _summary_and_conditions(plan: BcpPlan, payload: dict) -> dict[str, list[Missing]]:
    """The Summary BIA (name and signers) and each active workaround condition."""
    result: dict[str, list[Missing]] = {"summary": []}
    if not (plan.name or "").strip():
        result["summary"].append(_item("Enter the BCP name.", "summary.name"))
    result["summary"] += [
        _item(text, f"signer.{code}") for text, code in signers.problem_items(plan, payload)
    ]
    critical = [
        fn
        for fn in plan.functions
        if fn.in_bia and fn.category in payload["scope"]["workaround_categories"]
    ]
    for condition in payload["workaround"]["conditions"]:
        if not condition["active"]:
            continue
        code = condition["code"]
        items: list[Missing] = []
        if not any(row.condition_code == code for row in plan.workarounds):
            items.append(_item("Add at least one procedure.", f"condition.{code}.procedures"))
        for fn in critical:
            values = (fn.fields or {}).get(code, {})
            for column in condition["columns"]:
                if not column["active"] or not required_of(column, fn):
                    continue
                if not (values.get(column["code"]) or "").strip():
                    items.append(
                        _item(
                            f"{column['label']} of {fn.name} is required.",
                            f"condition.{code}.{fn.id}.{column['code']}",
                        )
                    )
        result[code] = items
    return result


def required_of(column: dict, function) -> bool:
    """Must this business critical function fill in the column (D69)?"""
    rule = column.get("required_for", "critical")
    if rule == "none":
        return False
    if rule == "rto_over_mtd":
        return copy.rto_over_mtd(function) is True
    return True


# --- Template ver.23 tabs (Rencana 5, D74) --------------------------------------------------


def _filled(*values) -> bool:
    return all((value or "").strip() for value in values)


def _lacking(*fields: tuple[str | None, str]) -> str:
    """The labels of the empty fields, joined with "and" ("" when every one is filled)."""
    return " and ".join(label for value, label in fields if not _filled(value))


def template_missing(plan: BcpPlan, payload: dict) -> dict[str, list[str]]:
    """The texts of `template_items`."""
    return texts(template_items(plan, payload))


def template_items(plan: BcpPlan, payload: dict) -> dict[str, list[Missing]]:
    from ...extensions import db
    from ...models import User
    from . import images, plans, template

    categories = payload["scope"]["workaround_categories"]
    critical = [fn for fn in plan.functions if fn.in_bia and fn.category in categories]
    found: dict[str, list[Missing]] = {}

    sites = plan.locations or {}
    items: list[Missing] = []
    for which, label in (("main", "main"), ("alt", "alternate")):
        site = sites.get(which) or {}
        # Work From Home has no building or address, as in the BIA (D88). A Hyspace location
        # without a site in the BIA still needs one here: people must know where to go.
        if images.works_from_home(plan, which):
            continue
        if not _filled(site.get("building"), site.get("address")):
            field = _first_empty(
                f"locations.{which}",
                ("building", site.get("building")),
                ("address", site.get("address")),
            )
            items.append(_item(f"Enter the building and address of the {label} location.", field))
    have = images.present(plan)
    items += [
        _item(message, f"image.{purpose}")
        for purpose, message in images.required(plan).items()
        if purpose not in have
    ]
    found["locations"] = items

    found["recovery"] = [
        _item(
            f"Set the priority, order and unit of {fn.name}.",
            _first_empty(
                f"recovery.{fn.id}",
                ("recovery_priority", fn.recovery_priority),
                ("recovery_order", fn.recovery_order),
                ("recovery_unit", fn.recovery_unit),
            ),
        )
        for fn in critical
        if not (fn.recovery_priority and fn.recovery_order and _filled(fn.recovery_unit))
    ]

    items = []
    roles = payload.get("crisis_teams") or {}
    for team in ("imt", "rtf"):
        label = team.upper()
        team_roles = roles.get(team, [])
        role_label = {role["code"]: ui_names.english(role["label"]) for role in team_roles}
        lead_label = role_label.get("lead", "Lead")
        members = [p for p in plan.people if p.team == team]
        for role in team_roles:
            count = sum(1 for p in members if p.crisis_role == role["code"])
            need = role.get("min_count") or (1 if role.get("required") else 0)
            if role.get("required") and count < need:
                items.append(
                    _item(
                        f"{label}: at least {need} {role_label[role['code']]}.",
                        f"teams.{team}.{role['code']}",
                    )
                )
        leads = [p for p in members if p.crisis_role == "lead"]
        for extra in leads[1:]:
            items.append(
                _item(
                    f"{label}: only one {lead_label} per team; change the role of {extra.name}.",
                    f"person.{extra.id}.crisis_role",
                )
            )
        if leads:
            lead = leads[0]
            user = db.session.get(User, lead.user_id) if lead.user_id else None
            # The lead signs the Proposal for Approval (D79), so they must be someone who can.
            if user is None:
                problem = f"pick {lead.name} from Users, as the {lead_label} signs"
            elif not user.is_active:
                problem = f"{lead.name} is no longer an active user"
            else:
                problem = signers.access_problem(user) or ""
            if problem:
                items.append(_item(f"{label} {lead_label}: {problem}.", f"person.{lead.id}.user"))
        for p in members:
            # Name only what is empty: a user's position is often there from their profile.
            lacking = _lacking((p.position, "position"), (p.phone_mobile, "mobile number"))
            if lacking:
                column = "position" if not _filled(p.position) else "phone_mobile"
                who = role_label.get(p.crisis_role or "", "Member")
                items.append(
                    _item(
                        f"{label} {who} {p.name}: enter the {lacking}.", f"person.{p.id}.{column}"
                    )
                )
    escalation = plan.escalation or {}
    if not _filled((escalation.get("director") or {}).get("name")):
        items.append(_item("Enter the director of the unit (Appendix 5).", "escalation.director"))
    if not _filled((escalation.get("cct_head") or {}).get("name")):
        items.append(_item("Enter the CCT Head of the unit (Appendix 5).", "escalation.cct_head"))
    found["teams"] = items

    items = []
    if not any(p.team == "staff_alt" for p in plan.people):
        items.append(
            _item("Add at least one staff member at the alternate location.", "staff.staff_alt")
        )
    for fn in critical:
        # The minimum starts from the BIA's staff required; the skills never do.
        lacking = _lacking((str(fn.min_staff or ""), "minimum staff"), (fn.skills, "skills needed"))
        if lacking:
            field = _first_empty(
                f"staff.{fn.id}", ("min_staff", fn.min_staff), ("skills", fn.skills)
            )
            items.append(_item(f"Set the {lacking} for {fn.name}.", field))
    found["staff"] = items

    items = []
    kinds = {c.kind for c in plan.contacts}
    if "internal" not in kinds:
        items.append(_item("Add at least one internal contact.", "contacts.internal"))
    if "emergency" not in kinds:
        items.append(_item("Add at least one emergency number.", "contacts.emergency"))
    if "external" not in kinds and template.outsourced(plans.bia_of(plan)):
        items.append(_item("Add the external parties the BIA depends on.", "contacts.external"))
    found["contacts"] = items

    items = []
    needs = [r for r in plan.readiness if r.kind == "need"]
    if not needs:
        items.append(_item("Add at least one need at the alternate location.", "readiness.needs"))
    if not any(r.kind == "checklist" for r in plan.readiness):
        items.append(_item("Add at least one checklist item.", "readiness.checklist"))
    unlisted = [r for r in needs if r.category == "applications" and not _filled(r.note)]
    if unlisted:
        items.append(
            _item(
                "List the applications needed at the alternate location.",
                f"readiness.{unlisted[0].id}.note",
            )
        )
    found["readiness"] = items

    items = []
    if not plan.history:
        items.append(_item("Add at least one document history row.", "document.history"))
    proposal = plan.proposal or {}
    if not _filled(proposal.get("rational")):
        items.append(
            _item("Enter the rationale of the Proposal for Approval.", "document.rational")
        )
    if (plan.doc_version or 1) >= 2 and not proposal.get("changes"):
        items.append(
            _item("Add the summary of changes (BCP version 2 and later).", "document.changes")
        )
    found["document"] = items
    return found
