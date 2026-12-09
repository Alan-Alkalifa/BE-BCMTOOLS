"""Files kept with a BIA. Today one: the Group's organisation structure, which the workbook's RA
Questionnaire asks to attach ("Lampirkan Organization Structure terkini").

A BIA has one current organisation structure; uploading another replaces it. A replaced or
removed one is kept for audit (MoM 9 Dec): the BIA's history of files, the Audit Trail and the
report list every version, who uploaded it and who replaced or removed it, and when. The file is
checked by its content, not only its name, and stored in the database with the BIA (as SCCA's
and RA's evidence files are), so it goes wherever the BIA goes.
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
    """The current organisation structure."""
    return next(
        (
            row
            for row in bia.attachments
            if row.purpose == ORG_STRUCTURE and row.superseded_at is None
        ),
        None,
    )


def org_structure_versions(bia: BiancaAssessment) -> list[BiancaAttachment]:
    """Every organisation structure the BIA had, the first one first."""
    rows = [row for row in bia.attachments if row.purpose == ORG_STRUCTURE]
    return sorted(rows, key=lambda row: (row.created_at or now_utc(), row.id or 0))


def _iso(moment) -> str | None:
    return moment.isoformat() + "Z" if moment else None


def attachment_dict(bia: BiancaAssessment, row: BiancaAttachment | None) -> dict | None:
    if row is None:
        return None
    return {
        "id": row.id,
        "filename": row.filename,
        "content_type": row.content_type,
        "size": row.size,
        "uploaded_by": row.uploaded_by.display_name if row.uploaded_by else None,
        "uploaded_at": _iso(row.created_at),
        "url": f"/api/bianca/assessments/{bia.id}/org-structure",
    }


def versions_list(bia: BiancaAssessment) -> list[dict]:
    """The history of the BIA's organisation structure, newest first, for its page."""
    out = []
    versions = org_structure_versions(bia)
    for number, row in enumerate(versions, start=1):
        who = row.superseded_by
        out.append(
            {
                "id": row.id,
                "version": number,
                "filename": row.filename,
                "content_type": row.content_type,
                "size": row.size,
                "sha256": row.sha256,
                "uploaded_by": row.uploaded_by.display_name if row.uploaded_by else None,
                "uploaded_at": _iso(row.created_at),
                "current": row.superseded_at is None,
                "superseded": row.superseded_reason,
                "superseded_by": who.display_name if who else None,
                "superseded_at": _iso(row.superseded_at),
                "url": f"/api/bianca/assessments/{bia.id}/org-structure/{row.id}",
            }
        )
    return out[::-1]


def org_structure_version(bia: BiancaAssessment, attachment_id: int) -> BiancaAttachment | None:
    return next((row for row in org_structure_versions(bia) if row.id == attachment_id), None)


def _supersede(bia: BiancaAssessment, user: User | None, reason: str) -> BiancaAttachment | None:
    """The current organisation structure stops being current; it stays, for audit."""
    old = org_structure(bia)
    if old is not None:
        old.superseded_at = now_utc()
        old.superseded_by_id = user.id if user else None
        old.superseded_reason = reason
    return old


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
    _supersede(bia, user, "replaced")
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


def remove_org_structure(bia: BiancaAssessment, user: User | None) -> BiancaAttachment | None:
    """The BIA has no organisation structure any more; the one it had stays, for audit."""
    old = _supersede(bia, user, "removed")
    if user is not None:
        bia.updated_by_id = user.id
    db.session.flush()
    return old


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
