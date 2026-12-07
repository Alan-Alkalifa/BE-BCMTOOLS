"""BCP > Manage: the lampiran images of the template (Rencana 5): the map, floor layout and
assembly areas of the locations (Lampiran 8-10, with an optional map of the main location)
and the workaround workflow (Lampiran 15).

PNG or JPEG, checked from the content, 5 MB at most, one per purpose. Saved at once, without a
new revision (as the BCP appendix), so unsaved edits on the open tab stay.
"""

from __future__ import annotations

import hashlib

from ...errors import ValidationFailed
from ...extensions import db
from ...models import BcpAttachment, BcpEvent, BcpPlan, User
from ..admin import audit
from ..scca.workdays import now_utc

PURPOSES = (
    "alt_site_map",
    "main_site_map",
    "alt_layout",
    "assembly_main",
    "assembly_alt",
    "workaround_flow",
)
# Lampiran 8, 9 and 10 (main location) are part of the template; the rest is optional (D79).
# The map of the main location is optional: the template's Lampiran 8 example shows it beside
# the alternate one (decided 5 Dec 2026).
REQUIRED = {
    "alt_site_map": "Upload the map of the alternate location (Appendix 8).",
    "alt_layout": "Upload the floor layout of the alternate location (Appendix 9).",
    "assembly_main": "Upload the assembly area of the main location (Appendix 10).",
}
# The location each required image shows. A location the BIA sets to Work From Home has no
# building, so it has no map, floor layout or assembly area to upload (D84, 7 Dec 2026).
SITE_OF = {"alt_site_map": "alt", "alt_layout": "alt", "assembly_main": "main"}
WORK_FROM_HOME = "work_from_home"
MAX_IMAGE_BYTES = 5 * 1024 * 1024
SIGNATURES = {b"\x89PNG\r\n\x1a\n": ("image/png", "png"), b"\xff\xd8\xff": ("image/jpeg", "jpg")}


def present(plan: BcpPlan) -> set[str]:
    return {row.purpose for row in plan.attachments if row.purpose in PURPOSES}


def works_from_home(plan: BcpPlan, which: str) -> bool:
    """Is the BCP's main ("main") or alternate ("alt") location Work From Home (from the BIA)?"""
    return ((plan.locations or {}).get(which) or {}).get("mode") == WORK_FROM_HOME


def required(plan: BcpPlan) -> dict[str, str]:
    """The images this BCP must have before Submit, with the message when one is missing."""
    return {
        purpose: message
        for purpose, message in REQUIRED.items()
        if not works_from_home(plan, SITE_OF[purpose])
    }


def image(plan: BcpPlan, purpose: str) -> BcpAttachment | None:
    return next((row for row in plan.attachments if row.purpose == purpose), None)


def _kind(data: bytes) -> tuple[str, str] | None:
    return next((kind for head, kind in SIGNATURES.items() if data.startswith(head)), None)


def store(plan: BcpPlan, purpose: str, filename: str | None, data: bytes, actor: User):
    if not data:
        raise ValidationFailed({"file": "Pick an image."})
    if len(data) > MAX_IMAGE_BYTES:
        raise ValidationFailed({"file": "The image is larger than 5 MB."})
    kind = _kind(data)
    if kind is None:
        raise ValidationFailed({"file": "Upload a PNG or JPEG image."})
    for old in [row for row in plan.attachments if row.purpose == purpose]:
        plan.attachments.remove(old)
    name = (filename or "").replace("\\", "/").rsplit("/", 1)[-1].strip()
    row = BcpAttachment(
        purpose=purpose,
        filename=(name or f"{purpose}.{kind[1]}")[-255:],
        content_type=kind[0],
        size=len(data),
        sha256=hashlib.sha256(data).hexdigest(),
        data=data,
        uploaded_by_id=actor.id,
        created_at=now_utc(),
    )
    plan.attachments.append(row)
    plan.updated_by_id = actor.id
    detail = {"purpose": purpose, "filename": row.filename}
    plan.events.append(BcpEvent(action="image_added", actor_id=actor.id, detail=detail))
    audit.record("bcp.image_added", actor, target=plan, detail={"ref_no": plan.ref_no, **detail})
    db.session.commit()
    return row


def remove(plan: BcpPlan, purpose: str, actor: User) -> None:
    old = image(plan, purpose)
    if old is None:
        return
    plan.attachments.remove(old)
    plan.updated_by_id = actor.id
    detail = {"purpose": purpose, "filename": old.filename}
    plan.events.append(BcpEvent(action="image_removed", actor_id=actor.id, detail=detail))
    audit.record("bcp.image_removed", actor, target=plan, detail={"ref_no": plan.ref_no, **detail})
    db.session.commit()


def info(plan: BcpPlan) -> dict:
    return {
        row.purpose: {
            "filename": row.filename,
            "size": row.size,
            "uploaded_at": row.created_at.isoformat() + "Z" if row.created_at else None,
        }
        for row in plan.attachments
        if row.purpose in PURPOSES
    }
