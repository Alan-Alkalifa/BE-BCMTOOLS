"""BCP > Manage: Export to Excel (D61), as SCCA's list exports: a title, the filters and the date
above a maroon header row, one row per BCP with the columns of the production Inquiry BCP."""

from __future__ import annotations

from io import BytesIO

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill

from ..sanitize import append_safe
from ..scca.workdays import local_today

REVISION = {"need_revision": "Need revision", "in_revision": "In revision"}

COLUMNS = [
    ("Current BCP ref. no.", lambda r: r["ref_no"]),
    ("BCP name", lambda r: r["name"]),
    ("Group", lambda r: r["org_group"]),
    ("Directorate", lambda r: r["directorate"]),
    ("Sub directorate", lambda r: r["sub_directorate"]),
    ("Status", lambda r: (r["status"] or "").replace("_", " ")),
    ("Revision", lambda r: REVISION.get(r.get("revision_state") or "")),
    ("Renews", lambda r: (r.get("renewal_of") or {}).get("ref_no") or ""),
    ("Needs sync", lambda r: "Yes" if r["needs_sync"] else ""),
    ("No longer required", lambda r: "Yes" if r["no_longer_required"] else ""),
    ("Source BIA ref. no.", lambda r: r["bia_ref_no"]),
    ("BIA version", lambda r: r["bia_version"]),
    ("BCP version", lambda r: r["doc_version"]),
    ("Critical functions", lambda r: r["critical"]),
    ("Coordinator", lambda r: r["coordinator"]),
    ("Config version", lambda r: r["config_code"]),
    ("Submitted by", lambda r: r["submitted_by"]),
    ("Submitted at", lambda r: (r["submitted_at"] or "")[:10] or None),
    ("Next step", lambda r: r["next_step"]),
    ("Last saved", lambda r: (r["updated_at"] or "")[:10] or None),
]


def workbook(rows: list[dict], filter_text: str) -> bytes:
    book = Workbook()
    sheet = book.active
    sheet.title = "Manage BCPs"
    sheet.append(["BCP Manage"])
    sheet["A1"].font = Font(bold=True, size=13)
    sheet.append([f"Filters: {filter_text}"])
    sheet.append([f"Exported {local_today().isoformat()} · {len(rows)} rows"])
    sheet.append([])
    sheet.append([name for name, _ in COLUMNS])
    header = sheet.max_row
    for cell in sheet[header]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="790008")
        cell.alignment = Alignment(vertical="center")
    for row in rows:
        # Text that starts like a formula stays text (formula injection).
        append_safe(sheet, [value(row) for _, value in COLUMNS])
    sheet.freeze_panes = sheet.cell(row=header + 1, column=1)
    for index, (name, _) in enumerate(COLUMNS, start=1):
        width = max(
            [len(name)]
            + [len(str(sheet.cell(r, index).value or "")) for r in range(header, sheet.max_row + 1)]
        )
        sheet.column_dimensions[sheet.cell(header, index).column_letter].width = min(width + 2, 48)
    buffer = BytesIO()
    book.save(buffer)
    return buffer.getvalue()
