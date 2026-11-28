"""Who signs a BCP (D46): the sign-off steps of its configuration version, with the signer the
coordinator picked for each step that comes from the BCP (Ketua RTF/IMT) or is chosen. A fixed
step is signed by the name and position the configuration prints."""

from __future__ import annotations

from ...extensions import db
from ...models import BcpPlan, User

PICKABLE = ("plan_role", "chosen")


def _user(user_id) -> User | None:
    return db.session.get(User, user_id) if isinstance(user_id, int) else None


def steps(plan: BcpPlan, payload: dict) -> list[dict]:
    picked = plan.signoff_users or {}
    rows = []
    for step in payload["approval_steps"]:
        pickable = step["signer_mode"] in PICKABLE
        user = _user(picked.get(step["code"])) if pickable else None
        rows.append(
            {
                "code": step["code"],
                "group": step["group"],
                "title": step["title"],
                "signer_mode": step["signer_mode"],
                "required": step["required"],
                "name": step.get("name"),
                "position": step.get("position"),
                "pickable": pickable,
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


def pickable_codes(payload: dict) -> set[str]:
    return {s["code"] for s in payload["approval_steps"] if s["signer_mode"] in PICKABLE}


def problems(plan: BcpPlan, payload: dict) -> list[str]:
    picked = plan.signoff_users or {}
    found = []
    for step in payload["approval_steps"]:
        if step["signer_mode"] not in PICKABLE:
            continue
        user_id = picked.get(step["code"])
        if not user_id:
            if step["required"]:
                found.append(f"Choose the signer for {step['title']}.")
            continue
        user = _user(user_id)
        if user is None or not user.is_active:
            name = (user.display_name or user.email) if user else "The signer"
            found.append(f"{step['title']}: {name} is no longer an active user.")
    return found
