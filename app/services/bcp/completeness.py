"""What a BCP still misses before it can be submitted, per tab: the Summary BIA (the BCP name and
the signers) and each active workaround condition of its configuration version (at least one
procedure; for a condition with extra fields, every active field of every business critical
function, as the production BCP marks them mandatory)."""

from __future__ import annotations

from ...models import BcpPlan
from . import copy, signers


def missing(plan: BcpPlan, payload: dict) -> dict[str, list[str]]:
    result: dict[str, list[str]] = {"summary": []}
    if not (plan.name or "").strip():
        result["summary"].append("Enter the BCP name.")
    result["summary"] += signers.problems(plan, payload)
    critical = [
        fn
        for fn in plan.functions
        if fn.in_bia and fn.category in payload["scope"]["workaround_categories"]
    ]
    for condition in payload["workaround"]["conditions"]:
        if not condition["active"]:
            continue
        code = condition["code"]
        items = []
        if not any(row.condition_code == code for row in plan.workarounds):
            items.append("Add at least one procedure.")
        for fn in critical:
            values = (fn.fields or {}).get(code, {})
            for column in condition["columns"]:
                if not column["active"] or not required_of(column, fn):
                    continue
                if not (values.get(column["code"]) or "").strip():
                    items.append(f"{column['label']} of {fn.name} is required.")
        result[code] = items
    result.update(template_missing(plan, payload))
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
    from ...extensions import db
    from ...models import User
    from . import images, plans, template

    categories = payload["scope"]["workaround_categories"]
    critical = [fn for fn in plan.functions if fn.in_bia and fn.category in categories]
    found: dict[str, list[str]] = {}

    sites = plan.locations or {}
    items = []
    for which, label in (("main", "main"), ("alt", "alternate")):
        site = sites.get(which) or {}
        # Work From Home has no building or address, as in the BIA (D88). A Hyspace location
        # without a site in the BIA still needs one here: people must know where to go.
        if images.works_from_home(plan, which):
            continue
        if not _filled(site.get("building"), site.get("address")):
            items.append(f"Enter the building and address of the {label} location.")
    have = images.present(plan)
    items += [message for purpose, message in images.required(plan).items() if purpose not in have]
    found["locations"] = items

    found["recovery"] = [
        f"Set the priority, order and unit of {fn.name}."
        for fn in critical
        if not (fn.recovery_priority and fn.recovery_order and _filled(fn.recovery_unit))
    ]

    items = []
    roles = payload.get("crisis_teams") or {}
    for team in ("imt", "rtf"):
        label = team.upper()
        members = [p for p in plan.people if p.team == team]
        for role in roles.get(team, []):
            count = sum(1 for p in members if p.crisis_role == role["code"])
            need = role.get("min_count") or (1 if role.get("required") else 0)
            if role.get("required") and count < need:
                items.append(f"{label}: at least {need} {role['label']}.")
        leads = [p for p in members if p.crisis_role == "lead"]
        if len(leads) > 1:
            items.append(f"Only one lead per team ({label}).")
        if leads:
            user = db.session.get(User, leads[0].user_id) if leads[0].user_id else None
            if user is None:
                items.append(f"The {label} lead must be a user to sign.")
            elif not user.is_active:
                items.append(f"The {label} lead, {leads[0].name}, is no longer an active user.")
            elif problem := signers.access_problem(user):
                items.append(f"The {label} lead: {problem}.")
        for p in members:
            # Name only what is empty: a user's position is often there from their profile.
            lacking = _lacking((p.position, "position"), (p.phone_mobile, "mobile number"))
            if lacking:
                items.append(f"{p.name}: enter the {lacking}.")
    escalation = plan.escalation or {}
    if not _filled((escalation.get("director") or {}).get("name")):
        items.append("Enter the director of the unit (Appendix 5).")
    if not _filled((escalation.get("cct_head") or {}).get("name")):
        items.append("Enter the CCT Head of the unit (Appendix 5).")
    found["teams"] = items

    items = []
    if not any(p.team == "staff_alt" for p in plan.people):
        items.append("Add at least one staff member at the alternate location.")
    for fn in critical:
        # The minimum starts from the BIA's staff required; the skills never do.
        lacking = _lacking((str(fn.min_staff or ""), "minimum staff"), (fn.skills, "skills needed"))
        if lacking:
            items.append(f"Set the {lacking} for {fn.name}.")
    found["staff"] = items

    items = []
    kinds = {c.kind for c in plan.contacts}
    if "internal" not in kinds:
        items.append("Add at least one internal contact.")
    if "emergency" not in kinds:
        items.append("Add at least one emergency number.")
    if "external" not in kinds and template.outsourced(plans.bia_of(plan)):
        items.append("Add the external parties the BIA depends on.")
    found["contacts"] = items

    items = []
    needs = [r for r in plan.readiness if r.kind == "need"]
    if not needs:
        items.append("Add at least one need at the alternate location.")
    if not any(r.kind == "checklist" for r in plan.readiness):
        items.append("Add at least one checklist item.")
    if any(r.category == "applications" and not _filled(r.note) for r in needs):
        items.append("List the applications needed at the alternate location.")
    found["readiness"] = items

    items = []
    if not plan.history:
        items.append("Add at least one document history row.")
    proposal = plan.proposal or {}
    if not _filled(proposal.get("rational")):
        items.append("Enter the rationale of the Proposal for Approval.")
    if (plan.doc_version or 1) >= 2 and not proposal.get("changes"):
        items.append("Add the summary of changes (BCP version 2 and later).")
    found["document"] = items
    return found
