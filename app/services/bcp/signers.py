"""Who signs a BCP (D46, D71-D73): the sign-off steps of its configuration version. The
coordinator picks the signer of each step that comes from the BCP (Ketua RTF/IMT) or is chosen;
a fixed step is signed by the user the configuration sets (printed with the name and position the
configuration gives, else the user's profile).

Rules: a step limited to a BCM role takes a user with an active assignment of that role, and the
BCP's coordinator or alternate signs only the steps that prepare it (Disiapkan oleh). Four eyes
(decision 5 Dec 2026): anyone else who made or changed the BCP (BCM Admin through
`bcp.manage_all`) signs only those steps too. The Administrator is let through while the
application is in development, so one account can try the whole flow.
"""

from __future__ import annotations

from types import SimpleNamespace

from ...extensions import db
from ...models import BcpPlan, User
from ...models.bianca.bcm_role import BcmRoleAssignment
from ..admin import rbac
from . import ui_names

# Ketua RTF/IMT come from the Crisis teams tab (D79); only chosen steps are picked here.
PICKABLE = ("chosen",)
# Ketua RTF/IMT: the crisis team whose minimum level (Crisis teams tab) the coordinator sees.
TEAMS = {"rtf_lead": "rtf", "imt_lead": "imt"}


# Workflow History actions that change what the BCP says: whoever did one has edited it.
EDIT_ACTIONS = frozenset(
    {
        "created",
        "saved",
        "synced",
        "template_filled",
        "moved_version",
        "function_removed",
        "image_added",
        "image_removed",
        "attachment_added",
        "attachment_removed",
    }
)


def editor_ids(plan: BcpPlan | SimpleNamespace) -> set[int]:
    """Who made or changed this BCP, beside its coordinator and alternate."""
    ids = {e.actor_id for e in getattr(plan, "events", ()) if e.action in EDIT_ACTIONS}
    ids.add(getattr(plan, "created_by_id", None))
    ids.discard(None)
    return ids


def _is_administrator(user: User) -> bool:
    return any(role.code == rbac.ADMINISTRATOR for role in user.roles)


def _user(user_id) -> User | None:
    return db.session.get(User, user_id) if isinstance(user_id, int) else None


def _label(user: User | None) -> str:
    return (user.display_name or user.email or "The signer") if user else "The signer"


def access_problem(user: User) -> str | None:
    """A signer approves on the BCP approval page, which needs BCP access: without it the step
    would wait until BCM moves it to someone else (found trying the whole flow, 8 Dec 2026)."""
    if "bcp.access" in rbac.permission_codes(user):
        return None
    return f"{_label(user)} has no access to BCP, so can't open the approval"


def role_problem(user_id: int, bcm_role: str | None) -> str | None:
    """Why `user_id` can't sign a step limited to `bcm_role` (None when it can)."""
    if not bcm_role:
        return None
    held = db.session.scalar(
        db.select(BcmRoleAssignment.id).where(
            BcmRoleAssignment.user_id == user_id,
            BcmRoleAssignment.role == bcm_role,
            BcmRoleAssignment.is_active.is_(True),
        )
    )
    return (
        None
        if held
        else f"needs a user with an active {bcm_role.replace('_', ' ').upper()} assignment"
    )


def user_problem(
    user_id: int | None,
    step: dict,
    plan: BcpPlan | SimpleNamespace | None = None,
    editing: int | None = None,
) -> str | None:
    """Why this user can't sign `step` (None when they can), without the step title. `editing`
    is the user saving the BCP right now: they count as one who changed it."""
    user = _user(user_id)
    if user is None or not user.is_active:
        return f"{_label(user)} is no longer an active user"
    if problem := access_problem(user):
        return problem
    if problem := role_problem(user.id, step.get("bcm_role")):
        return problem
    if (
        plan is not None
        and step["group"] != "prepared"
        and user.id in (plan.coordinator_id, plan.alternate_id)
    ):
        return f"{_label(user)} is this BCP's coordinator or alternate and can't sign this step"
    if (
        plan is not None
        and step["group"] != "prepared"
        and (user.id == editing or user.id in editor_ids(plan))
        and not _is_administrator(user)
    ):
        return f"{_label(user)} made or changed this BCP and can't also sign this step"
    return None


def _min_level(step: dict, payload: dict) -> str | None:
    team = TEAMS.get(step.get("plan_role") or "")
    if step["signer_mode"] != "plan_role" or team is None:
        return None
    roles = (payload.get("crisis_teams") or {}).get(team) or []
    lead = next((role for role in roles if role["code"] == "lead"), None)
    return lead.get("min_level") if lead else None


def steps(plan: BcpPlan, payload: dict) -> list[dict]:
    picked = plan.signoff_users or {}
    rows = []
    for step in payload["approval_steps"]:
        pickable = step["signer_mode"] in PICKABLE
        from_teams = step["signer_mode"] == "plan_role"
        if from_teams:
            user_id = lead_of(plan, TEAMS.get(step.get("plan_role") or ""))
        else:
            user_id = picked.get(step["code"]) if pickable else step.get("user_id")
        user = _user(user_id)
        fixed = step["signer_mode"] == "fixed"
        rows.append(
            {
                "code": step["code"],
                "group": step["group"],
                "title": step["title"],
                # The screens' name (D102); `title` stays the template's, as the document prints it.
                "ui_title": ui_names.english(step["title"]),
                "signer_mode": step["signer_mode"],
                "required": step["required"],
                "name": (step.get("name") or (user.display_name if user else None))
                if fixed
                else None,
                "position": (step.get("position") or (user.job_title if user else None))
                if fixed
                else None,
                "pickable": pickable,
                "from_teams": from_teams,
                "bcm_role": step.get("bcm_role"),
                "min_level": _min_level(step, payload),
                "user": {
                    "id": user.id,
                    "display_name": user.display_name or user.email,
                    "email": user.email,
                    "job_title": user.job_title,
                }
                if user
                else None,
            }
        )
    return rows


def lead_of(plan: BcpPlan, team: str | None) -> int | None:
    """The Ketua of a crisis team (the first one, D79), when they are a user."""
    lead = next((p for p in plan.people if p.team == team and p.crisis_role == "lead"), None)
    return lead.user_id if lead else None


def pickable_codes(payload: dict) -> set[str]:
    return {s["code"] for s in payload["approval_steps"] if s["signer_mode"] in PICKABLE}


FIXED_HINT = (
    " It is set in BCP configuration: ask BCM to change the signer there (Administration ›"
    " BCP configuration), or change the coordinator or alternate in the BIA."
)


def conflicts(
    payload: dict, picked: dict | None, coordinator_id: int | None, alternate_id: int | None
) -> list[str]:
    """The steps whose signer (picked, or fixed in the configuration) couldn't sign with these
    coordinators: what a sync or Move to V{n} would leave to fix before Submit."""
    holder = SimpleNamespace(coordinator_id=coordinator_id, alternate_id=alternate_id)
    picked = picked or {}
    titles = []
    for step in payload["approval_steps"]:
        user_id = (
            picked.get(step["code"]) if step["signer_mode"] in PICKABLE else step.get("user_id")
        )
        if user_id and user_problem(user_id, step, holder):
            titles.append(ui_names.english(step["title"]))
    return titles


def problems(plan: BcpPlan, payload: dict) -> list[str]:
    return [text for text, _ in problem_items(plan, payload)]


def problem_items(plan: BcpPlan, payload: dict) -> list[tuple[str, str]]:
    """What stops each step's signer, with the step's code (Summary BIA marks that row)."""
    picked = plan.signoff_users or {}
    found = []
    for step in payload["approval_steps"]:
        if step["signer_mode"] in PICKABLE:
            user_id = picked.get(step["code"])
            if not user_id:
                if step["required"]:
                    title = ui_names.english(step["title"])
                    found.append((f"Choose the signer for {title}.", step["code"]))
                continue
        elif step["signer_mode"] == "plan_role":
            # Reported on the Crisis teams tab (completeness.template_missing).
            continue
        else:
            user_id = step.get("user_id")
            if not user_id:
                # A version published before D71 prints the fixed signer by name only.
                continue
        if problem := user_problem(user_id, step, plan):
            hint = FIXED_HINT if step["signer_mode"] == "fixed" else ""
            found.append((f"{ui_names.english(step['title'])}: {problem}.{hint}", step["code"]))
    return found
