"""Excel download of an RA's sign-off history (the Sign-off history card on the Sign-off tab).

One sheet in the style of the module's other exports (services/ra/monitoring.py write_workbook:
a bold title, a header block, a dark-red header row, frozen header, widths, wrapped text, text
that starts like a formula kept as text): the RA and who exported it, then one row per event
and review comment, oldest first. The labels are the ones the card shows."""

from __future__ import annotations

import re
from datetime import datetime
from io import BytesIO

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill

from ...models import RaAssessment, RaSignoffEvent, User
from ...models.ra import REASONS
from ..sanitize import append_safe, clean_filename
from ..scca.workdays import local, now_utc
from . import texts

MIME_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
MODULE_TITLES = {"head_office": "RA HO", "branch": "RA Branch"}
STATUS_LABELS = {"draft": "Draft", "in_signoff": "In approval", "approved": "Final"}
# What the card says for each action (on_behalf is an approval given for someone else).
ACTION_LABELS = {
    "submitted": "Submitted for approval",
    "approved": "Approved",
    "on_behalf": "Approved on behalf",
    "returned": "Rejected",
    "reopened": "Reopened",
    "accepted": "Accepted the revision",
    "reassigned": "Signer changed",
}
# The RA's tabs, as a review comment names the tab it is on.
TAB_LABELS = {
    "details": "Details",
    "hazards": "Hazards",
    "summary": "Risk summary",
    "signoff": "Sign-off",
}
# header, column width
COLUMNS = (
    ("Date and time (WIB)", 20),
    ("Action", 24),
    ("Step", 46),
    ("On behalf of", 28),
    ("By", 26),
    ("Comment", 54),
    ("Attachment", 34),
)
DATE_TIME_FORMAT = "dd mmm yyyy hh:mm"
HEADER_FILL = "790008"
_UNSAFE_FILENAME = re.compile(r'[\\/:*?"<>|\x00-\x1f]')


def filename(assessment: RaAssessment) -> str:
    """ "<ref no> sign-off history.xlsx", with nothing a file name can't hold."""
    ref = _UNSAFE_FILENAME.sub("-", assessment.ref_no or f"RA {assessment.id}")
    return f"{clean_filename(ref, 120) or 'RA'} sign-off history.xlsx"


def _name(user: User | None) -> str:
    return (user.name if user else None) or ""


def on_behalf_of(event: RaSignoffEvent) -> str:
    """ "Rina → Stand In" for a signer change, the signer an approval was given for, else empty
    (as the card's second part of the line)."""
    if event.action == "reassigned":
        return f"{_name(event.for_user) or 'Nobody'} → {_name(event.to_user) or '—'}"
    if event.on_behalf:
        return _name(event.for_user) or "the signer"
    return ""


def action_label(event: RaSignoffEvent) -> str:
    key = "on_behalf" if event.on_behalf else "reopened" if texts.is_reopen(event) else event.action
    return ACTION_LABELS.get(key, event.action)


def _step(labels: dict[str, str], role: str | None) -> str:
    if role == "admin":
        return "BCM"
    return labels.get(role or "", role or "")


def rows(assessment: RaAssessment) -> list[list]:
    """One row per event and review comment, oldest first, as the columns above."""
    labels = {step.code: step.label for step in texts.steps(assessment.formula_version)}
    events = [
        (
            event.created_at,
            0,
            event.id,
            [
                local(event.created_at).replace(microsecond=0),
                action_label(event),
                _step(labels, event.role),
                on_behalf_of(event),
                _name(event.user),
                event.comment or "",
                event.attachment.filename if event.attachment else "",
            ],
        )
        for event in assessment.signoff_events
    ]
    comments = [
        (
            comment.created_at,
            1,
            comment.id,
            [
                local(comment.created_at).replace(microsecond=0),
                f"Review comment · {TAB_LABELS.get(comment.tab, comment.tab)}",
                _step(labels, comment.author_role),
                "",
                _name(comment.author),
                comment.body,
                "",
            ],
        )
        for comment in assessment.comments
    ]
    return [row for *_, row in sorted(events + comments, key=lambda item: item[:3])]


def build(
    assessment: RaAssessment, exporter: User | None, now: datetime | None = None
) -> tuple[bytes, str]:
    """The workbook and its file name."""
    location = assessment.location
    kind = assessment.formula_version.kind
    moment = local(now or now_utc())
    book = Workbook()
    sheet = book.active
    sheet.title = "Sign-off history"
    sheet.append([f"{MODULE_TITLES.get(kind, 'RA')} sign-off history"])
    sheet["A1"].font = Font(bold=True, size=13)
    block = [
        ("RA ref. no.", assessment.ref_no or ""),
        ("Branch" if kind == "branch" else "Building", f"{location.code} {location.name}".strip()),
        ("RA period", assessment.period_year),
        ("Reason", REASONS.get(assessment.reason or "", assessment.reason or "")),
        ("Status", STATUS_LABELS.get(assessment.status, assessment.status)),
        (
            "Exported on",
            f"{moment:%d %b %Y, %H:%M} WIB by {_name(exporter) or 'BCM Tools'}",
        ),
    ]
    for label, value in block:
        append_safe(sheet, [label, value])
        sheet.cell(sheet.max_row, 1).font = Font(bold=True)
        sheet.cell(sheet.max_row, 2).alignment = Alignment(horizontal="left")
    sheet.append([])
    sheet.append([name for name, _ in COLUMNS])
    header = sheet.max_row
    for cell in sheet[header]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor=HEADER_FILL)
        cell.alignment = Alignment(vertical="center", wrap_text=True)
    for values in rows(assessment):
        append_safe(sheet, values)
        sheet.cell(sheet.max_row, 1).number_format = DATE_TIME_FORMAT
        for cell in sheet[sheet.max_row]:
            cell.alignment = Alignment(vertical="top", wrap_text=True)
    sheet.freeze_panes = sheet.cell(row=header + 1, column=1)
    for index, (_, width) in enumerate(COLUMNS, start=1):
        sheet.column_dimensions[sheet.cell(header, index).column_letter].width = width
    buffer = BytesIO()
    book.save(buffer)
    return buffer.getvalue(), filename(assessment)
