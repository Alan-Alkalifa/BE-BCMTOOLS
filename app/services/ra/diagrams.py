"""The team charts shown beside the location profile: the recovery team structure and the
location call tree, one of each per kind (RA and RA Branch).

By default both kinds show the pictures of the HO workbook's LCP sheets ("LCP-Recovery Team
Structure" and "LCP-Call Tree"), kept in `diagrams/`. BCM can replace a picture in
Administration > RA configuration > Team diagrams, and go back to the workbook's. The charts
belong to a configuration version: changed in the draft, live once it is published. An RA's
pages and downloads show the charts of its own version.
"""

from __future__ import annotations

import hashlib
import struct
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import cache
from pathlib import Path

from werkzeug.exceptions import NotFound

from ...errors import ValidationFailed
from ...extensions import db
from ...models import RaFormulaVersion, RaVersionDiagram, User
from ...models.ra import KINDS
from .formula import active_version

DEFAULTS = Path(__file__).parent / "diagrams"
DIAGRAMS = {
    "recovery_team": "Recovery team structure",
    "call_tree": "Location call tree",
}
TYPES = {"image/png": "png", "image/jpeg": "jpeg"}
MAX_BYTES = 5 * 1024 * 1024
MAX_SIDE = 10_000


@dataclass(frozen=True)
class Picture:
    """A chart as it is shown: the uploaded one or the workbook's."""

    data: bytes
    content_type: str
    width: int
    height: int
    custom: bool
    filename: str
    sha256: str
    updated_at: datetime | None = None
    updated_by: str | None = None

    @property
    def extension(self) -> str:
        return TYPES[self.content_type]


def image_size(data: bytes) -> tuple[str, int, int] | None:
    """(content type, width, height) of a PNG or JPEG, read from its header; None otherwise."""
    if data[:8] == b"\x89PNG\r\n\x1a\n" and data[12:16] == b"IHDR" and len(data) >= 24:
        width, height = struct.unpack(">II", data[16:24])
        return "image/png", width, height
    if data[:2] != b"\xff\xd8":
        return None
    at = 2
    while at + 4 <= len(data):
        if data[at] != 0xFF:
            return None
        marker = data[at + 1]
        if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
            at += 2
            continue
        (length,) = struct.unpack(">H", data[at + 2 : at + 4])
        # Start of frame (SOF0–SOF15, except DHT, JPG and DAC): height, then width.
        if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
            if at + 9 > len(data):
                return None
            height, width = struct.unpack(">HH", data[at + 5 : at + 9])
            return "image/jpeg", width, height
        at += 2 + length
    return None


def check(kind: str, diagram: str) -> None:
    if kind not in KINDS:
        raise ValidationFailed({"kind": f"Use one of: {', '.join(KINDS)}."})
    if diagram not in DIAGRAMS:
        raise NotFound("Diagram not found.")


@cache
def _default(diagram: str) -> Picture:
    data = (DEFAULTS / f"{diagram}.png").read_bytes()
    content_type, width, height = image_size(data)  # type: ignore[misc]
    return Picture(
        data=data,
        content_type=content_type,
        width=width,
        height=height,
        custom=False,
        filename=f"{diagram}.png",
        sha256=hashlib.sha256(data).hexdigest(),
    )


def _row(version: RaFormulaVersion | None, diagram: str) -> RaVersionDiagram | None:
    if version is None:
        return None
    return next((row for row in version.diagrams if row.diagram == diagram), None)


def picture(kind: str, diagram: str, version: RaFormulaVersion | None = None) -> Picture:
    """The chart of a version (default: the module's active one): the uploaded one, else the
    workbook's."""
    check(kind, diagram)
    row = _row(version or active_version(kind), diagram)
    if row is None:
        return _default(diagram)
    return Picture(
        data=row.data,
        content_type=row.content_type,
        width=row.width,
        height=row.height,
        custom=True,
        filename=row.filename,
        sha256=row.sha256,
        updated_at=row.updated_at,
        updated_by=row.updated_by.display_name if row.updated_by else None,
    )


def view(kind: str, diagram: str, version: RaFormulaVersion | None = None) -> dict:
    """What RA configuration shows of a chart (without the image itself)."""
    check(kind, diagram)
    version = version or active_version(kind)
    row = _row(version, diagram)
    base = {
        "diagram": diagram,
        "label": DIAGRAMS[diagram],
        "kind": kind,
        "version_code": version.code if version else None,
    }
    if row is None:
        default = _default(diagram)
        return {
            **base,
            "custom": False,
            "filename": None,
            "content_type": default.content_type,
            "width": default.width,
            "height": default.height,
            "size": len(default.data),
            "version": default.sha256[:12],
            "updated_at": None,
            "updated_by": None,
        }
    return {
        **base,
        "custom": True,
        "filename": row.filename,
        "content_type": row.content_type,
        "width": row.width,
        "height": row.height,
        "size": row.size,
        "version": row.sha256[:12],
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
        "updated_by": row.updated_by.display_name if row.updated_by else None,
    }


def views(kind: str, version: RaFormulaVersion | None = None) -> list[dict]:
    return [view(kind, diagram, version) for diagram in DIAGRAMS]


def put(version: RaFormulaVersion, diagram: str, file, actor: User | None) -> dict:
    """Replace a version's chart with a PNG or JPEG of 5 MB or less; returns what was stored
    (no draft check, audit or commit: the configuration service does those)."""
    check(version.kind, diagram)
    if file is None:
        raise ValidationFailed({"file": "Choose an image."})
    data = file.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ValidationFailed({"file": "Use an image of 5 MB or less."})
    found = image_size(data)
    if found is None:
        raise ValidationFailed({"file": "Use a PNG or JPEG image."})
    content_type, width, height = found
    if not (0 < width <= MAX_SIDE and 0 < height <= MAX_SIDE):
        raise ValidationFailed({"file": f"Use an image of at most {MAX_SIDE} pixels a side."})
    filename = (file.filename or f"{diagram}.{TYPES[content_type]}").replace("\\", "/")
    filename = filename.rsplit("/", 1)[-1][:255]
    row = _row(version, diagram)
    if row is None:
        row = RaVersionDiagram(diagram=diagram)
        version.diagrams.append(row)
    row.filename = filename
    row.content_type = content_type
    row.width, row.height = width, height
    row.size = len(data)
    row.sha256 = hashlib.sha256(data).hexdigest()
    row.data = data
    row.updated_by = actor
    row.updated_at = datetime.now(UTC).replace(tzinfo=None)
    db.session.flush()
    return {"diagram": diagram, "filename": filename, "size": len(data)}


def clear(version: RaFormulaVersion, diagram: str) -> str | None:
    """Go back to the workbook's picture in a version; returns the removed file's name."""
    check(version.kind, diagram)
    row = _row(version, diagram)
    if row is None:
        return None
    filename = row.filename
    version.diagrams.remove(row)
    db.session.flush()
    return filename
