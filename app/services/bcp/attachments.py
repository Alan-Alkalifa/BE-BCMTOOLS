"""The optional BCP appendix (D38, D44): one Word or PDF file kept with the BCP, as the production
BCP's "Attachment Lampiran BCP". Uploading another replaces it. The file is checked by its
content (the BIA module's `sniff`, read only) and stored in the database with the BCP.

Uploading or removing does not change the BCP's revision: it is saved at once, apart from the
tab forms, so an open form can still be saved after it.
"""

from __future__ import annotations

import hashlib

from ...errors import ValidationFailed
from ...extensions import db
from ...models import BcpAttachment, BcpEvent, BcpPlan, User
from ..admin import audit
from ..bianca.attachments import sniff, sniff_evidence
from ..scca.workdays import now_utc

APPENDIX = "appendix"
ON_BEHALF_EVIDENCE = "approval_evidence"
MAX_BYTES = 10 * 1024 * 1024
# content type -> extension
TYPES = {
    "application/pdf": "pdf",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": "docx",
}


def appendix(plan: BcpPlan) -> BcpAttachment | None:
    return next((row for row in plan.attachments if row.purpose == APPENDIX), None)


def store(plan: BcpPlan, filename: str | None, data: bytes, actor: User) -> BcpAttachment:
    if not data:
        raise ValidationFailed({"file": "Pick the BCP appendix file."})
    if len(data) > MAX_BYTES:
        raise ValidationFailed({"file": "Use a file of 10 MB or less."})
    content_type = sniff(data)
    if content_type not in TYPES:
        raise ValidationFailed({"file": "Upload a Word (.docx) or PDF file."})
    for old in [row for row in plan.attachments if row.purpose == APPENDIX]:
        plan.attachments.remove(old)
    name = (filename or "").replace("\\", "/").rsplit("/", 1)[-1].strip()
    row = BcpAttachment(
        purpose=APPENDIX,
        filename=(name or f"lampiran-bcp.{TYPES[content_type]}")[-255:],
        content_type=content_type,
        size=len(data),
        sha256=hashlib.sha256(data).hexdigest(),
        data=data,
        uploaded_by_id=actor.id,
        created_at=now_utc(),
    )
    plan.attachments.append(row)
    plan.updated_by_id = actor.id
    plan.events.append(
        BcpEvent(action="attachment_added", actor_id=actor.id, detail={"filename": row.filename})
    )
    audit.record(
        "bcp.attachment_added",
        actor,
        target=plan,
        detail={"ref_no": plan.ref_no, "filename": row.filename},
    )
    db.session.commit()
    return row


def remove(plan: BcpPlan, actor: User) -> None:
    old = appendix(plan)
    if old is None:
        return
    plan.attachments.remove(old)
    plan.updated_by_id = actor.id
    plan.events.append(
        BcpEvent(action="attachment_removed", actor_id=actor.id, detail={"filename": old.filename})
    )
    audit.record(
        "bcp.attachment_removed",
        actor,
        target=plan,
        detail={"ref_no": plan.ref_no, "filename": old.filename},
    )
    db.session.commit()


def info(plan: BcpPlan) -> dict | None:
    row = appendix(plan)
    if row is None:
        return None
    uploader = db.session.get(User, row.uploaded_by_id) if row.uploaded_by_id else None
    return {
        "filename": row.filename,
        "content_type": row.content_type,
        "size": row.size,
        "uploaded_by": (uploader.display_name or uploader.email) if uploader else None,
        "uploaded_at": row.created_at.isoformat() + "Z" if row.created_at else None,
    }


def store_evidence(
    plan: BcpPlan, actor: User | None, filename: str | None, data: bytes
) -> BcpAttachment:
    """Validate and store on-behalf approval evidence on the BCP."""
    if not data:
        raise ValidationFailed({"file": "Attach the evidence (the approver's email or memo)."})
    if len(data) > MAX_BYTES:
        raise ValidationFailed({"file": "Use a file of 10 MB or less."})
    content_type = sniff_evidence(data, filename)
    if content_type is None:
        raise ValidationFailed({"file": "Use a PDF, PNG, JPG, Outlook .msg or .eml file."})
    ext_map = {
        "application/pdf": "pdf",
        "image/png": "png",
        "image/jpeg": "jpg",
        "application/vnd.ms-outlook": "msg",
        "message/rfc822": "eml",
    }
    name = (filename or "").replace("\\", "/").rsplit("/", 1)[-1].strip()
    row = BcpAttachment(
        purpose=ON_BEHALF_EVIDENCE,
        filename=(name or f"evidence.{ext_map[content_type]}")[-255:],
        content_type=content_type,
        size=len(data),
        sha256=hashlib.sha256(data).hexdigest(),
        data=data,
        uploaded_by_id=actor.id if actor else None,
        created_at=now_utc(),
    )
    plan.attachments.append(row)
    db.session.flush()
    return row
