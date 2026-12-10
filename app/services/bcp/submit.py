"""Submit a BCP (D36, D46–D48): the Group's BCM coordinator or alternate sends a complete draft
for approval. It becomes `in_approval` and read-only (no withdraw, D47); its sign-off steps are
snapshot from its configuration version with the signers picked on the Summary BIA tab. The
approval itself (each step's decision, reminders, final) belongs to the approval module.
"""

from __future__ import annotations

from werkzeug.exceptions import Conflict, Forbidden

from ...errors import ValidationFailed
from ...extensions import db
from ...models import BcpEvent, BcpPlan, BcpSignoff, User
from ..admin import audit
from ..scca.workdays import now_utc
from . import completeness, config, plans, signers

# The BCP page's tabs that can miss something, in the order the page shows them; the workaround
# conditions sit between Recovery priority and Crisis teams (FE BcpRecord.vue).
TABS_BEFORE = {"summary": "Summary BIA", "locations": "Locations", "recovery": "Recovery priority"}
TABS_AFTER = {
    "teams": "Crisis teams",
    "staff": "Staff",
    "contacts": "Contacts",
    "readiness": "Readiness",
    "document": "Document",
}


def incomplete_message(missing: dict[str, list[str]], payload: dict) -> str:
    """Why Submit refuses, naming every tab that still misses something and how many things (T4:
    the message used to stop after the first three items). The first such tab's items are spelled
    out; the others are listed by name and count, since each tab lists its own items above its
    form and counts them on its badge."""
    conditions = {
        row["code"]: row["title"].split(":")[0].strip() or row["title"]
        for row in payload["workaround"]["conditions"]
    }
    labels = {**TABS_BEFORE, **conditions, **TABS_AFTER}
    tabs = [(code, label, missing[code]) for code, label in labels.items() if missing.get(code)]
    tabs += [(code, code, items) for code, items in missing.items() if items and code not in labels]
    total = sum(len(items) for _, _, items in tabs)
    _, first_label, first_items = tabs[0]
    message = (
        f"The BCP isn't complete: {total} {'item' if total == 1 else 'items'} to fill in. "
        f"{first_label} ({len(first_items)}): {' '.join(first_items)}"
    )
    if len(tabs) > 1:
        rest = ", ".join(f"{label} ({len(items)})" for _, label, items in tabs[1:])
        message += f" Also: {rest}. Each tab lists what it still needs."
    return message


def submit(plan: BcpPlan, revision: int, actor: User) -> BcpPlan:
    if plan.status == "draft" and not plans.can_edit(plan, actor):
        raise Forbidden("Only the Group's BCM coordinator or alternate submits its BCP.")
    if plan.status != "draft":
        raise Conflict(plans.LOCKED.get(plan.status, "Only a draft BCP can be submitted."))
    if plan.revision != revision:
        raise Conflict("This BCP changed. Reload it before continuing.")
    payload = config.load(plan.config_version_id).payload
    missing = completeness.missing(plan, payload)
    if any(missing.values()):
        raise ValidationFailed({"bcp": incomplete_message(missing, payload)})
    now = now_utc()
    plan.signoffs.clear()
    db.session.flush()
    pending = None
    for seq, step in enumerate(signers.steps(plan, payload), 1):
        user = step["user"]
        signs = user is not None or step["signer_mode"] == "fixed"
        if signs and pending is None:
            pending = step["code"]
        plan.signoffs.append(
            BcpSignoff(
                seq=seq,
                step_code=step["code"],
                step_group=step["group"],
                title=step["title"],
                signer_mode=step["signer_mode"],
                user_id=user["id"] if user else None,
                # A fixed step prints the configuration's name and position (else the profile).
                name=step["name"]
                if step["signer_mode"] == "fixed"
                else user["display_name"]
                if user
                else None,
                position=step["position"]
                if step["signer_mode"] == "fixed"
                else user["job_title"]
                if user
                else None,
                required=step["required"],
                status="pending" if signs else None,
                pending_since=now if step["code"] == pending else None,
            )
        )
    plan.status = "in_approval"
    plan.pending_step = pending
    plan.submitted_at = now
    plan.revision += 1
    plan.updated_by_id = actor.id
    plan.events.append(BcpEvent(action="submitted", actor_id=actor.id, detail={}))
    audit.record("bcp.submitted", actor, target=plan, detail={"ref_no": plan.ref_no})
    db.session.commit()
    return plan
