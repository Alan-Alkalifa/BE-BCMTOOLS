"""Files kept with a BIA. Today one: the Group's organisation structure, which the workbook's RA
Questionnaire asks to attach ("Lampirkan Organization Structure terkini").

A BIA keeps one organisation structure; uploading another replaces it. The file is checked by
its content, not only its name, and stored in the database with the BIA (as SCCA's and RA's
evidence files are), so it goes wherever the BIA goes.
"""

from __future__ import annotations

import hashlib
import zipfile
from io import BytesIO

from ...errors import ValidationFailed
from ...extensions import db
from ...models import BiancaAssessment, BiancaAttachment, User
from ..scca.workdays import now_utc

ORG_STRUCTURE = "org_structure"
ON_BEHALF_EVIDENCE = "on_behalf_evidence"
MAX_BYTES = 10 * 1024 * 1024
# content type -> extension
TYPES = {
    "application/pdf": "pdf",
    "image/png": "png",
    "image/jpeg": "jpg",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation": "pptx",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": "docx",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": "xlsx",
    "application/vnd.ms-visio.drawing.main+xml": "vsdx",
}
ALLOWED = "PDF, PNG, JPG, PowerPoint, Word, Excel or Visio (.vsdx)"
# The part every Office Open XML file of each kind has.
_BY_EXTENSION = {extension: kind for kind, extension in TYPES.items()}
_OFFICE_PARTS = {
    "ppt/presentation.xml": _BY_EXTENSION["pptx"],
    "word/document.xml": _BY_EXTENSION["docx"],
    "xl/workbook.xml": _BY_EXTENSION["xlsx"],
    "visio/document.xml": _BY_EXTENSION["vsdx"],
}


def sniff(data: bytes) -> str | None:
    """The file's real type, from its content."""
    if data.startswith(b"%PDF-"):
        return "application/pdf"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"PK\x03\x04"):
        try:
            with zipfile.ZipFile(BytesIO(data)) as archive:
                names = set(archive.namelist())
        except zipfile.BadZipFile:
            return None
        return next((kind for part, kind in _OFFICE_PARTS.items() if part in names), None)
    return None


def org_structure(bia: BiancaAssessment) -> BiancaAttachment | None:
    return next((row for row in bia.attachments if row.purpose == ORG_STRUCTURE), None)


def attachment_dict(bia: BiancaAssessment, row: BiancaAttachment | None) -> dict | None:
    if row is None:
        return None
    return {
        "id": row.id,
        "filename": row.filename,
        "content_type": row.content_type,
        "size": row.size,
        "uploaded_by": row.uploaded_by.display_name if row.uploaded_by else None,
        "uploaded_at": row.created_at.isoformat() + "Z" if row.created_at else None,
        "url": f"/api/bianca/assessments/{bia.id}/org-structure",
    }


def store_org_structure(
    bia: BiancaAssessment, user: User | None, filename: str | None, data: bytes
) -> BiancaAttachment:
    """Keep `data` as the BIA's organisation structure, replacing the one it had."""
    if not data:
        raise ValidationFailed({"file": "Pick the Group's organisation structure file."})
    if len(data) > MAX_BYTES:
        raise ValidationFailed({"file": "Use a file of 10 MB or less."})
    content_type = sniff(data)
    if content_type is None:
        raise ValidationFailed({"file": f"Use a {ALLOWED} file."})
    for old in [row for row in bia.attachments if row.purpose == ORG_STRUCTURE]:
        bia.attachments.remove(old)
    name = (filename or "").replace("\\", "/").rsplit("/", 1)[-1].strip()
    row = BiancaAttachment(
        purpose=ORG_STRUCTURE,
        filename=(name or f"organisation-structure.{TYPES[content_type]}")[-255:],
        content_type=content_type,
        size=len(data),
        sha256=hashlib.sha256(data).hexdigest(),
        data=data,
        uploaded_by_id=user.id if user else None,
        created_at=now_utc(),
    )
    bia.attachments.append(row)
    if user is not None:
        bia.updated_by_id = user.id
    db.session.flush()
    return row


def remove_org_structure(bia: BiancaAssessment, user: User | None) -> None:
    for old in [row for row in bia.attachments if row.purpose == ORG_STRUCTURE]:
        bia.attachments.remove(old)
    if user is not None:
        bia.updated_by_id = user.id


def sniff_evidence(data: bytes, filename: str | None) -> str | None:
    """Real file type for on-behalf evidence: PDF, PNG, JPG, Outlook .msg or .eml."""
    head = data[:8]
    if head.startswith(b"%PDF-"):
        return "application/pdf"
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if head.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if head.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1") and (filename or "").lower().endswith(
        ".msg"
    ):
        return "application/vnd.ms-outlook"
    if (filename or "").lower().endswith(".eml"):
        text = data[:4096].decode("utf-8", "replace").lower()
        if any(
            line.startswith(("from:", "subject:", "received:", "date:"))
            for line in text.splitlines()
        ):
            return "message/rfc822"
    return None


def store_evidence(
    bia: BiancaAssessment, user: User | None, filename: str | None, data: bytes
) -> BiancaAttachment:
    """Validate and store on-behalf approval evidence with the BIA."""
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
    row = BiancaAttachment(
        purpose=ON_BEHALF_EVIDENCE,
        filename=(name or f"evidence.{ext_map[content_type]}")[-255:],
        content_type=content_type,
        size=len(data),
        sha256=hashlib.sha256(data).hexdigest(),
        data=data,
        uploaded_by_id=user.id if user else None,
        created_at=now_utc(),
    )
    bia.attachments.append(row)
    db.session.flush()
    return row
    db.session.flush()
