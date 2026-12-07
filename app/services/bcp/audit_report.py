"""BCP Audit Trail query, readable labels, Excel workbook and PDF report."""

from __future__ import annotations

import io
import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from xml.sax.saxutils import escape

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from reportlab.lib import colors
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfgen.canvas import Canvas
from reportlab.platypus import (
    BaseDocTemplate,
    Frame,
    Image,
    PageTemplate,
    Paragraph,
    Spacer,
    Table,
    TableStyle,
)
from sqlalchemy import and_, or_

from ...extensions import db
from ...models import AuditEvent, BcpPlan, User
from ..admin.mail_layout import LOGO_PATH
from ..sanitize import append_safe
from ..scca.workdays import local, local_today, now_utc
from . import approval_pdf

PDF_MIME_TYPE = "application/pdf"
XLSX_MIME_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
PDF_ROW_LIMIT = 1000
EXCEL_ROW_LIMIT = 10000
WIB_OFFSET = timedelta(hours=7)

BCP_GROUPS: dict[str, tuple[str, ...]] = {
    "plans": (
        "bcp.created",
        "bcp.saved",
        "bcp.function_removed",
        "bcp.attachment_added",
        "bcp.attachment_removed",
        "bcp.image_added",
        "bcp.image_removed",
        "bcp.template_filled",
        "bcp.synced",
        "bcp.moved_version",
        "bcp.invalidated",
    ),
    "signoff": (
        "bcp.submitted",
        "bcp.approved",
        "bcp.rejected",
        "bcp.finalised",
        "bcp.reassigned",
        "bcp.approved_on_behalf",
        "bcp.commented",
    ),
    "reminders": (
        "bcp.approval_reminded",
        "bcp.approval_escalated",
        "bcp.renewal_reminded",
        "bcp.renewal_notice",
    ),
    "exports": ("bcp.exported",),
    "settings": ("bcp.settings_updated",),
}

ACTION_LABELS: dict[str, str] = {
    "created": "Created BCP",
    "saved": "Saved BCP tab",
    "function_removed": "Removed business function",
    "attachment_added": "Uploaded attachment",
    "attachment_removed": "Removed attachment",
    "image_added": "Uploaded diagram/image",
    "image_removed": "Removed diagram/image",
    "template_filled": "Filled template tabs",
    "synced": "Synced with BIA",
    "moved_version": "Moved configuration version",
    "invalidated": "Invalidated (organization change)",
    "submitted": "Submitted for approval",
    "approved": "Approved step",
    "rejected": "Returned for changes",
    "finalised": "Final approved",
    "reassigned": "Step reassigned",
    "approved_on_behalf": "Approved on behalf",
    "commented": "Added review comment",
    "approval_reminded": "Approval reminder sent",
    "approval_escalated": "Approval escalated",
    "renewal_reminded": "Manual review reminder sent",
    "renewal_notice": "Review notice sent",
    "exported": "Exported BCP",
    "settings_updated": "Reminder settings updated",
}

SECTION_LABELS = {
    "summary": "Summary BIA",
    "locations": "Locations",
    "recovery": "Recovery strategy",
    "teams": "Crisis teams",
    "staff": "Critical staff",
    "contacts": "Contacts",
    "readiness": "Readiness",
    "document": "Document control",
}


@dataclass(slots=True)
class BcpAuditFilters:
    plan_id: int | None = None
    group: str | None = None
    event: str | None = None
    date_from: date | None = None
    date_to: date | None = None
    q: str | None = None

    def describe(self, plan: BcpPlan | None = None) -> str:
        parts: list[str] = []
        if self.plan_id is not None:
            ref = (plan.ref_no if plan else None) or f"BCP #{self.plan_id}"
            grp = f" ({plan.org_group})" if plan and plan.org_group else ""
            parts.append(f"BCP: {ref}{grp}")
        if self.group and self.group in BCP_GROUPS:
            parts.append(f"Group: {self.group}")
        if self.event:
            parts.append(f"Action: {action_label(f'bcp.{self.event}')}")
        if self.date_from or self.date_to:
            start = self.date_from.strftime("%d %b %Y") if self.date_from else "…"
            end = self.date_to.strftime("%d %b %Y") if self.date_to else "…"
            parts.append(f"Period: {start} – {end}")
        if self.q:
            parts.append(f"Search: “{self.q}”")
        return " · ".join(parts) if parts else "All BCP activity"


def action_label(event: str) -> str:
    code = event.removeprefix("bcp.")
    return ACTION_LABELS.get(code, code.replace("_", " ").replace(".", " ").capitalize())


def _wib_str(dt: datetime | None) -> str:
    if dt is None:
        return "—"
    return local(dt).strftime("%d %b %Y %H:%M")


def _section_label(code: object) -> str:
    text = str(code)
    return SECTION_LABELS.get(text, text.replace("_", " ").capitalize())


def format_detail(row: AuditEvent) -> str:
    detail = row.detail if isinstance(row.detail, dict) else {}
    action = row.event.removeprefix("bcp.")
    parts: list[str] = []

    if section := detail.get("section"):
        parts.append(_section_label(section))
    if isinstance(detail.get("sections"), list) and detail["sections"]:
        parts.append(", ".join(_section_label(s) for s in detail["sections"]))
    if tab := detail.get("tab_label") or detail.get("tab"):
        parts.append(str(tab))
    if step := detail.get("title") or detail.get("step"):
        parts.append(str(step))
    if action == "reassigned" and (detail.get("from") or detail.get("to")):
        parts.append(f"{detail.get('from') or '—'} → {detail.get('to') or '—'}")
    elif action == "moved_version" and (detail.get("from") or detail.get("to")):
        parts.append(f"{detail.get('from') or '—'} → {detail.get('to') or '—'}")
    if on_behalf_of := detail.get("on_behalf_of"):
        parts.append(f"for {on_behalf_of}")
    if action == "synced":
        from_bia, to_bia = detail.get("from_bia"), detail.get("to_bia")
        if from_bia and to_bia and from_bia != to_bia:
            parts.append(f"{from_bia} → {to_bia}")
        elif to_bia:
            parts.append(f"from {to_bia}")
        if reasons := detail.get("reasons"):
            if isinstance(reasons, list):
                parts.append(", ".join(str(r).replace("_", " ") for r in reasons))
    if name := detail.get("name"):
        parts.append(str(name))
    if purpose := detail.get("purpose"):
        parts.append(str(purpose).replace("_", " "))
    if filename := detail.get("filename"):
        parts.append(str(filename))
    if view := detail.get("view"):
        parts.append(str(view).replace("_", " ").replace(".", " · "))
    if fmt := detail.get("format"):
        parts.append(str(fmt).upper())
    if isinstance(detail.get("rows"), int):
        parts.append(f"{detail['rows']} rows")
    if isinstance(detail.get("working_days"), int):
        parts.append(f"{detail['working_days']} working days waiting")
    if detail.get("auto") is True:
        parts.append("automatic")
    if isinstance(detail.get("days_left"), int):
        days_left = detail["days_left"]
        parts.append(f"{-days_left} days overdue" if days_left < 0 else f"{days_left} days left")
    elif detail.get("kind") == "overdue":
        parts.append("Overdue")
    if renewal_date := detail.get("renewal_date"):
        parts.append(f"due {renewal_date}")
    if reason := detail.get("reason") or detail.get("note"):
        parts.append(f"“{reason}”")
    return " · ".join(parts)


def bcp_query(filters: BcpAuditFilters):
    """Build filtered `AuditEvent` SQLAlchemy query for `bcp.*` activity."""
    query = (
        db.select(AuditEvent)
        .where(AuditEvent.event.like("bcp.%"))
        .order_by(AuditEvent.created_at.desc(), AuditEvent.id.desc())
    )
    if filters.group and (patterns := BCP_GROUPS.get(filters.group)):
        query = query.where(or_(*(AuditEvent.event.like(p) for p in patterns)))
    if filters.event:
        clean = filters.event.removeprefix("bcp.")
        query = query.where(AuditEvent.event == f"bcp.{clean}")
    if filters.plan_id is not None:
        query = query.where(
            or_(
                and_(
                    AuditEvent.target_type == "bcp_plans",
                    AuditEvent.target_id == filters.plan_id,
                ),
                AuditEvent.detail["plan_id"].as_integer() == filters.plan_id,
            )
        )
    if filters.date_from is not None:
        start_utc = datetime.combine(filters.date_from, time.min) - WIB_OFFSET
        query = query.where(AuditEvent.created_at >= start_utc)
    if filters.date_to is not None:
        end_utc = datetime.combine(filters.date_to + timedelta(days=1), time.min) - WIB_OFFSET
        query = query.where(AuditEvent.created_at < end_utc)
    if filters.q:
        like = f"%{filters.q}%"
        matching = db.select(BcpPlan.id).where(
            or_(
                BcpPlan.ref_no.ilike(like),
                BcpPlan.name.ilike(like),
                BcpPlan.org_group.ilike(like),
                BcpPlan.directorate.ilike(like),
            )
        )
        query = query.outerjoin(User, User.id == AuditEvent.actor_id).where(
            or_(
                AuditEvent.username.ilike(like),
                User.display_name.ilike(like),
                AuditEvent.detail["ref_no"].as_string().ilike(like),
                AuditEvent.detail["org_group"].as_string().ilike(like),
                AuditEvent.detail["group"].as_string().ilike(like),
                AuditEvent.detail["directorate"].as_string().ilike(like),
                and_(
                    AuditEvent.target_type == "bcp_plans",
                    AuditEvent.target_id.in_(matching),
                ),
            )
        )
    return query


def load_plans_map(rows: Sequence[AuditEvent], plan: BcpPlan | None = None) -> dict[int, BcpPlan]:
    """Batch-load referenced `BcpPlan` records so list/exports resolve Group and Directorate."""
    if plan is not None:
        return {plan.id: plan}
    ids = {row.target_id for row in rows if row.target_type == "bcp_plans" and row.target_id}
    if not ids:
        return {}
    plans = db.session.scalars(db.select(BcpPlan).where(BcpPlan.id.in_(ids))).all()
    return {p.id: p for p in plans}


def _target_meta(
    row: AuditEvent,
    plans_by_id: dict[int, BcpPlan],
) -> tuple[str, str, str]:
    detail = row.detail if isinstance(row.detail, dict) else {}
    linked = (
        plans_by_id.get(row.target_id)
        if row.target_type == "bcp_plans" and row.target_id is not None
        else None
    )
    ref = detail.get("ref_no") or (linked.ref_no if linked else None)
    org_group = (
        detail.get("org_group") or detail.get("group") or (linked.org_group if linked else None)
    )
    directorate = detail.get("directorate") or (linked.directorate if linked else None)
    if not ref and row.event == "bcp.settings_updated":
        org_group = org_group or "BCP Reminder & Escalation Settings"
    elif not ref and row.event == "bcp.exported":
        org_group = org_group or "BCP Export"
    return str(ref or "—"), str(org_group or "—"), str(directorate or "—")


def _actor_label(row: AuditEvent) -> tuple[str, str]:
    if row.actor is not None:
        return row.actor.display_name or row.actor.username, row.username or row.actor.username
    if row.username:
        return row.username, row.username
    return "BCM Tools (System)", "—"


def build_xlsx(
    rows: list[AuditEvent],
    filters: BcpAuditFilters,
    *,
    printed_by: User | None = None,
    plan: BcpPlan | None = None,
) -> bytes:
    """Build a 2-sheet Excel Audit Trail report (`Summary` + `Audit Trail`)."""
    wb = Workbook()
    ws_sum = wb.active
    assert ws_sum is not None
    ws_sum.title = "Summary"
    ws_log = wb.create_sheet("Audit Trail")

    thin_side = Side(style="thin", color="E2E8F0")
    header_side = Side(style="thin", color="5C0006")
    cell_border = Border(left=thin_side, right=thin_side, top=thin_side, bottom=thin_side)
    header_border = Border(left=header_side, right=header_side, top=header_side, bottom=header_side)
    header_fill = PatternFill("solid", fgColor="790008")
    header_font = Font(bold=True, color="FFFFFF")
    zebra_fill = PatternFill("solid", fgColor="F8FAFC")
    bold_font = Font(bold=True)

    exported_rows = list(reversed(rows[:EXCEL_ROW_LIMIT]))
    plans_by_id = load_plans_map(exported_rows, plan)
    scope_label = (
        f"{plan.ref_no or f'BCP #{plan.id}'} — {plan.org_group or '—'}"
        if plan is not None
        else (f"BCP #{filters.plan_id}" if filters.plan_id else "All BCP Activity")
    )
    generated_at = _wib_str(now_utc()) + " WIB"
    printer = (printed_by.display_name or printed_by.username) if printed_by else "—"

    ws_sum.append(["BCP Audit Trail Report"])
    ws_sum["A1"].font = Font(bold=True, size=14, color="790008")
    ws_sum.append(
        [f"PT Bank CIMB Niaga Tbk · Business Continuity Management · Scope: {scope_label}"]
    )
    ws_sum["A2"].font = Font(size=10, color="475569")
    ws_sum.append([])

    meta_rows = [
        ("Filters applied", filters.describe(plan)),
        ("Generated at", generated_at),
        ("Generated by", printer),
        ("Total matching events", len(rows)),
        (
            "Rows included",
            f"{len(exported_rows)} (latest {EXCEL_ROW_LIMIT} shown)"
            if len(rows) > EXCEL_ROW_LIMIT
            else len(exported_rows),
        ),
    ]
    for label, val in meta_rows:
        append_safe(ws_sum, [label, val])
        r = ws_sum.max_row
        ws_sum.cell(r, 1).font = bold_font
        ws_sum.cell(r, 1).border = cell_border
        ws_sum.cell(r, 2).border = cell_border

    ws_sum.append([])
    append_safe(ws_sum, ["Breakdown by Action", "Count"])
    hdr = ws_sum.max_row
    for col in range(1, 3):
        cell = ws_sum.cell(hdr, col)
        cell.fill = header_fill
        cell.font = header_font
        cell.border = header_border
    counts = Counter(action_label(row.event) for row in rows)
    for label, total in counts.most_common():
        append_safe(ws_sum, [label, total])
        r = ws_sum.max_row
        for col in range(1, 3):
            ws_sum.cell(r, col).border = cell_border
        ws_sum.cell(r, 2).number_format = "#,##0"
        ws_sum.cell(r, 2).alignment = Alignment(horizontal="right")

    ws_sum.column_dimensions["A"].width = 36
    ws_sum.column_dimensions["B"].width = 48

    ws_log.views.sheetView[0].showGridLines = True
    ws_log.append(["BCP Audit Trail Log"])
    ws_log["A1"].font = Font(bold=True, size=13, color="790008")
    ws_log.append(
        [f"Filters: {filters.describe(plan)} · Exported {local_today().strftime('%d %b %Y')}"]
    )
    ws_log["A2"].font = Font(size=10, color="475569")
    ws_log.append([])

    columns = [
        ("#", "int"),
        ("Timestamp (WIB)", "text"),
        ("BCP Ref. No.", "text"),
        ("Group", "text"),
        ("Directorate", "text"),
        ("Action", "text"),
        ("Actor", "text"),
        ("Username", "text"),
        ("Details", "text"),
        ("IP Address", "text"),
    ]
    append_safe(ws_log, [c_name for c_name, _ in columns])
    log_hdr = ws_log.max_row
    ws_log.row_dimensions[log_hdr].height = 24
    for col_idx, (_, kind) in enumerate(columns, start=1):
        cell = ws_log.cell(log_hdr, col_idx)
        cell.fill = header_fill
        cell.font = header_font
        cell.border = header_border
        cell.alignment = Alignment(
            horizontal="right" if kind == "int" else "left", vertical="center"
        )

    for idx, row in enumerate(exported_rows, start=1):
        ref, org_group, directorate = _target_meta(row, plans_by_id)
        actor_name, username = _actor_label(row)
        append_safe(
            ws_log,
            [
                idx,
                _wib_str(row.created_at),
                ref,
                org_group,
                directorate,
                action_label(row.event),
                actor_name,
                username,
                format_detail(row) or "—",
                row.ip or "—",
            ],
        )
        excel_row = ws_log.max_row
        ws_log.row_dimensions[excel_row].height = 20
        for col_idx, (_, kind) in enumerate(columns, start=1):
            cell = ws_log.cell(excel_row, col_idx)
            cell.border = cell_border
            if idx % 2 == 0:
                cell.fill = zebra_fill
            cell.alignment = Alignment(
                horizontal="right" if kind == "int" else "left",
                vertical="center",
            )

    ws_log.freeze_panes = ws_log.cell(row=log_hdr + 1, column=1)
    last_col = ws_log.cell(log_hdr, len(columns)).column_letter
    ws_log.auto_filter.ref = f"A{log_hdr}:{last_col}{ws_log.max_row}"
    widths = [7, 20, 18, 28, 24, 28, 24, 26, 48, 16]
    for col_idx, width in enumerate(widths, start=1):
        ws_log.column_dimensions[ws_log.cell(log_hdr, col_idx).column_letter].width = width

    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


class _NumberedCanvas(Canvas):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._saved_page_states: list[dict] = []

    def showPage(self):
        self._saved_page_states.append(dict(self.__dict__))
        self._startPage()

    def save(self):
        num_pages = len(self._saved_page_states)
        for state in self._saved_page_states:
            self.__dict__.update(state)
            self.setFont("Helvetica", 7)
            self.setFillColor(colors.grey)
            self.drawCentredString(
                approval_pdf.PAGE[0] / 2,
                approval_pdf.MARGIN - 2,
                f"Page {self._pageNumber} of {num_pages}",
            )
            super().showPage()
        super().save()


class _AuditPdfDoc(BaseDocTemplate):
    def __init__(self, buffer: io.BytesIO, scope: str, generated: str):
        super().__init__(
            buffer,
            pagesize=approval_pdf.PAGE,
            leftMargin=approval_pdf.MARGIN,
            rightMargin=approval_pdf.MARGIN,
            topMargin=approval_pdf.MARGIN + 4,
            bottomMargin=approval_pdf.MARGIN + 4,
            title=f"BCP Audit Trail Report · {scope}",
            author="PT Bank CIMB Niaga Tbk · BCM Tools",
            subject="BCP Audit Trail",
        )
        self.scope = scope
        self.generated = generated
        frame = Frame(
            approval_pdf.MARGIN,
            approval_pdf.MARGIN + 4,
            approval_pdf.WIDTH,
            approval_pdf.PAGE[1] - 2 * approval_pdf.MARGIN - 8,
            id="body",
        )
        self.addPageTemplates([PageTemplate(id="page", frames=[frame], onPage=self._decorate)])

    def _decorate(self, canvas, _doc):
        canvas.saveState()
        canvas.setFont("Helvetica-Bold", 7)
        canvas.setFillColor(approval_pdf.CIMB_RED)
        canvas.drawString(
            approval_pdf.MARGIN,
            approval_pdf.PAGE[1] - approval_pdf.MARGIN + 2,
            "PT Bank CIMB Niaga Tbk · Business Continuity Management",
        )
        canvas.setFillColor(colors.red)
        canvas.drawRightString(
            approval_pdf.PAGE[0] - approval_pdf.MARGIN,
            approval_pdf.PAGE[1] - approval_pdf.MARGIN + 2,
            "CONFIDENTIAL",
        )
        canvas.setFillColor(colors.grey)
        canvas.setFont("Helvetica", 6)
        canvas.drawString(
            approval_pdf.MARGIN,
            approval_pdf.MARGIN - 2,
            f"BCP Audit Trail ({self.scope}) · Generated {self.generated}",
        )
        canvas.drawRightString(
            approval_pdf.PAGE[0] - approval_pdf.MARGIN,
            approval_pdf.MARGIN - 2,
            "Proprietary of PT Bank CIMB Niaga Tbk · BCM Audit Log",
        )
        canvas.restoreState()


_ORG_BANNER_STYLE = ParagraphStyle(
    "bcp_audit_org_banner",
    fontName="Helvetica-Bold",
    fontSize=8.5,
    leading=11,
    textColor=approval_pdf.CIMB_RED,
)
_SUBTITLE_STYLE = ParagraphStyle(
    "bcp_audit_subtitle",
    fontName="Helvetica",
    fontSize=8.5,
    leading=11,
    textColor=colors.HexColor("#475569"),
)


def _pdf_header(title: str, scope: str) -> Table:
    text_block = [
        approval_pdf._p(
            "PT Bank CIMB Niaga Tbk · Business Continuity Management",
            _ORG_BANNER_STYLE,
        ),
        approval_pdf._p(title, approval_pdf.TITLE),
        approval_pdf._p(scope, _SUBTITLE_STYLE),
    ]
    if LOGO_PATH.exists():
        logo = Image(str(LOGO_PATH), width=34, height=34)
        header = Table([[logo, text_block]], colWidths=[44, approval_pdf.WIDTH - 44])
    else:
        header = Table([[text_block]], colWidths=[approval_pdf.WIDTH])
    header.setStyle(
        TableStyle(
            [
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("LEFTPADDING", (0, 0), (-1, -1), 0),
                ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                ("TOPPADDING", (0, 0), (-1, -1), 0),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
            ]
        )
    )
    return header


def _pairs(items: Sequence[tuple[str, object]]) -> Table:
    rows = [
        [approval_pdf._p(label, approval_pdf.BOLD), approval_pdf._p(val)] for label, val in items
    ]
    tbl = Table(rows, colWidths=[52 * mm, approval_pdf.WIDTH - 52 * mm])
    tbl.setStyle(
        TableStyle(
            [
                ("GRID", (0, 0), (-1, -1), 0.5, approval_pdf.GRID),
                ("BACKGROUND", (0, 0), (0, -1), approval_pdf.LIGHT),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("TOPPADDING", (0, 0), (-1, -1), 3),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
            ]
        )
    )
    return tbl


def _grid(
    headers: Sequence[str],
    body_rows: Sequence[Sequence[object]],
    widths_mm: Sequence[float],
) -> Table:
    head = [Paragraph(escape(str(h)), approval_pdf.HEAD_TEXT) for h in headers]
    data = [head, *[[approval_pdf._p(cell) for cell in row] for row in body_rows]]
    total_w = sum(widths_mm)
    col_widths = [approval_pdf.WIDTH * (w / total_w) for w in widths_mm]
    tbl = Table(data, colWidths=col_widths, repeatRows=1)
    tbl.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), approval_pdf.NAVY),
                ("GRID", (0, 0), (-1, -1), 0.5, approval_pdf.GRID),
                ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, approval_pdf.LIGHT]),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("TOPPADDING", (0, 0), (-1, -1), 3),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
            ]
        )
    )
    return tbl


def build_pdf(
    rows: list[AuditEvent],
    filters: BcpAuditFilters,
    *,
    printed_by: User | None = None,
    plan: BcpPlan | None = None,
) -> bytes:
    """Build a landscape A4 PDF Audit Trail report styled consistently with BCP reports."""
    buffer = io.BytesIO()
    generated = _wib_str(now_utc()) + " WIB"
    scope = (
        f"{plan.ref_no or f'BCP #{plan.id}'} – {plan.org_group or '—'}"
        if plan is not None
        else (f"BCP #{filters.plan_id}" if filters.plan_id else "All BCP")
    )
    printer = (printed_by.display_name or printed_by.username) if printed_by else "—"
    limited = rows[:PDF_ROW_LIMIT]
    plans_by_id = load_plans_map(limited, plan)
    report_title = (
        f"BCP Audit Trail Report · {plan.ref_no}"
        if plan and plan.ref_no
        else "BCP Audit Trail Report"
    )

    doc = _AuditPdfDoc(buffer, scope, generated)
    event_rows: list[list[object]] = []
    for row in limited:
        ref, org_group, _ = _target_meta(row, plans_by_id)
        actor_name, _ = _actor_label(row)
        event_rows.append(
            [
                _wib_str(row.created_at),
                f"{ref}\n{org_group}" if org_group != "—" else ref,
                action_label(row.event),
                format_detail(row) or "—",
                actor_name,
                row.ip or "—",
            ]
        )

    story = [
        _pdf_header(report_title, scope),
        Spacer(1, 6),
        approval_pdf._band("Report Metadata"),
        Spacer(1, 3),
        _pairs(
            [
                ("Scope", scope),
                ("Filters applied", filters.describe(plan)),
                ("Generated at", generated),
                ("Generated by", printer),
                ("Total matching events", len(rows)),
                (
                    "Events shown in PDF",
                    f"{len(limited)} (latest {PDF_ROW_LIMIT} shown; export Excel for all)"
                    if len(rows) > PDF_ROW_LIMIT
                    else len(limited),
                ),
            ]
        ),
        Spacer(1, 8),
        approval_pdf._band("Activity Summary by Action"),
        Spacer(1, 3),
        _grid(
            ["Action", "Count"],
            [
                [label, count]
                for label, count in Counter(action_label(r.event) for r in rows).most_common()
            ]
            or [["No events", 0]],
            [125, 30],
        ),
        Spacer(1, 8),
        approval_pdf._band("Audit Events (Newest First)"),
        Spacer(1, 3),
        _grid(
            ["When (WIB)", "BCP / Group", "Action", "Details", "Actor", "IP"],
            event_rows or [["—", "—", "No events match the selected filters.", "—", "—", "—"]],
            [26, 38, 32, 62, 26, 18],
        ),
    ]
    doc.build(story, canvasmaker=_NumberedCanvas)
    return buffer.getvalue()


def report_filename(
    ext: str,
    filters: BcpAuditFilters,
    plan: BcpPlan | None = None,
) -> str:
    def slug(text: str | None) -> str:
        return re.sub(r"[^A-Za-z0-9]+", "-", text or "").strip("-")

    if filters.plan_id is not None:
        ref_slug = slug(plan.ref_no if plan else None) or f"BCP-{filters.plan_id}"
        grp_slug = slug(plan.org_group if plan else None)
        suffix = f"{ref_slug}_{grp_slug}" if grp_slug else ref_slug
        return f"BCP_Audit_Trail_{suffix}.{ext}"
    return f"BCP_Audit_Trail_{local_today().isoformat()}.{ext}"
