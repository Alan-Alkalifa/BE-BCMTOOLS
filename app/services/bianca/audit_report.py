"""BIANCA Audit Trail query, readable labels, Excel workbook and PDF report."""

from __future__ import annotations

import io
import re
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from reportlab.lib import colors
from reportlab.lib.styles import ParagraphStyle
from reportlab.platypus import (
    BaseDocTemplate,
    Frame,
    Image,
    PageTemplate,
    Spacer,
    Table,
    TableStyle,
)
from sqlalchemy import and_, or_

from ...extensions import db
from ...models import AuditEvent, BiancaAssessment, User
from ...models.bianca import constants as c
from ..admin.mail_layout import LOGO_PATH
from ..sanitize import append_safe
from ..scca.workdays import local, local_today, now_utc
from . import report_pdf

PDF_MIME_TYPE = "application/pdf"
XLSX_MIME_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
PDF_ROW_LIMIT = 1000
EXCEL_ROW_LIMIT = 10000
WIB_OFFSET = timedelta(hours=7)

BIANCA_GROUPS: dict[str, tuple[str, ...]] = {
    "assessments": (
        "bianca.created",
        "bianca.updated",
        "bianca.uploaded",
        "bianca.deleted",
        "bianca.attached",
        "bianca.detached",
        "bianca.comment_added",
    ),
    "signoff": (
        "bianca.submitted",
        "bianca.approved",
        "bianca.email_approved",
        "bianca.rejected",
        "bianca.email_rejected",
        "bianca.finalised",
        "bianca.reassigned",
        "bianca.approved_on_behalf",
        "bianca.invalidated",
    ),
    "reminders": (
        "bianca.nudged",
        "bianca.approval_nudged",
        "bianca.reminded",
        "bianca.escalated",
        "bianca.approval_escalated",
        "bianca.renewal_notice",
        "bianca.renewal_nudged",
        "bianca.renewal_started",
        "bianca.renewal_created",
    ),
    "exports": (
        "bianca.workbook_exported",
        "bianca.report_downloaded",
        "bianca.section_exported",
        "bianca.monitoring_exported",
    ),
    "settings": (
        "bianca.settings_updated",
        "bianca.bcm_role.%",
    ),
}

ACTION_LABELS: dict[str, str] = {
    "created": "Created BIA",
    "updated": "Edited BIA",
    "uploaded": "Uploaded Excel workbook",
    "deleted": "Deleted BIA",
    "attached": "Attached org structure",
    "detached": "Removed org structure",
    "comment_added": "Added review comment",
    "submitted": "Submitted for approval",
    "approved": "Approved step",
    "email_approved": "Approved step (via email)",
    "rejected": "Returned for changes",
    "email_rejected": "Returned for changes (via email)",
    "finalised": "Final approved",
    "reassigned": "Step reassigned",
    "approved_on_behalf": "Approved on behalf",
    "invalidated": "Invalid after an organization change",
    "nudged": "Manual reminder sent",
    "approval_nudged": "Manual reminder sent",
    "reminded": "Automatic reminder sent",
    "escalated": "Approval escalated",
    "approval_escalated": "Approval escalated",
    "renewal_notice": "Renewal notice sent",
    "renewal_nudged": "Manual renewal reminder sent",
    "renewal_started": "Renewal draft started",
    "renewal_created": "Renewal draft created",
    "workbook_exported": "Exported BIA workbook",
    "report_downloaded": "Downloaded BIA PDF report",
    "section_exported": "Exported monitoring section",
    "monitoring_exported": "Exported monitoring workbook",
    "settings_updated": "Reminder settings updated",
    "bcm_role.create": "Operational BCM role created",
    "bcm_role.update": "Operational BCM role updated",
}

SECTION_LABELS = {
    "signoff": "Sign off page",
    "ra": "RA questionnaire",
    "functions": "Business functions",
    "approval": "Approval template",
}

STATUS_LABELS = {
    "changed": "Status changes",
    "draft": "Draft",
    "returned": "Returned for changes",
    "in_approval": "In approval",
    "final": "Final",
    "deleted": "Deleted",
    "cancelled": "Cancelled",
}

LEGACY_STATUS_EVENTS: dict[str, tuple[str, ...]] = {
    "changed": (
        "bianca.created",
        "bianca.uploaded",
        "bianca.renewal_started",
        "bianca.submitted",
        "bianca.rejected",
        "bianca.email_rejected",
        "bianca.finalised",
        "bianca.deleted",
    ),
    "draft": (
        "bianca.created",
        "bianca.uploaded",
        "bianca.updated",
        "bianca.attached",
        "bianca.detached",
        "bianca.rejected",
        "bianca.email_rejected",
        "bianca.renewal_started",
    ),
    "returned": (
        "bianca.rejected",
        "bianca.email_rejected",
    ),
    "in_approval": (
        "bianca.submitted",
        "bianca.approved",
        "bianca.email_approved",
        "bianca.approved_on_behalf",
        "bianca.reassigned",
        "bianca.comment_added",
        "bianca.nudged",
        "bianca.approval_nudged",
        "bianca.reminded",
        "bianca.escalated",
        "bianca.approval_escalated",
    ),
    "final": (
        "bianca.finalised",
        "bianca.renewal_notice",
        "bianca.renewal_nudged",
        "bianca.renewal_created",
    ),
    "deleted": ("bianca.deleted",),
}


@dataclass(slots=True)
class BiancaAuditFilters:
    assessment_id: int | None = None
    group: str | None = None
    status: str | None = None
    event: str | None = None
    date_from: date | None = None
    date_to: date | None = None
    q: str | None = None

    def describe(self, bia: BiancaAssessment | None = None) -> str:
        parts: list[str] = []
        if self.assessment_id is not None:
            ref = (bia.ref_no if bia else None) or f"BIA #{self.assessment_id}"
            grp = f" ({bia.org_group})" if bia and bia.org_group else ""
            parts.append(f"BIA: {ref}{grp}")
        if self.group and self.group in BIANCA_GROUPS:
            parts.append(f"Group: {self.group}")
        if self.status and self.status != "all":
            parts.append(f"Status: {STATUS_LABELS.get(self.status, self.status)}")
        if self.event:
            parts.append(f"Action: {action_label(f'bianca.{self.event}')}")
        if self.date_from or self.date_to:
            start = self.date_from.strftime("%d %b %Y") if self.date_from else "…"
            end = self.date_to.strftime("%d %b %Y") if self.date_to else "…"
            parts.append(f"Period: {start} – {end}")
        if self.q:
            parts.append(f"Search: “{self.q}”")
        return " · ".join(parts) if parts else "All BIANCA activity"


def action_label(event: str) -> str:
    code = event.removeprefix("bianca.")
    return ACTION_LABELS.get(code, code.replace("_", " ").replace(".", " ").capitalize())


def _wib_str(dt: datetime | None) -> str:
    if dt is None:
        return "—"
    return local(dt).strftime("%d %b %Y %H:%M")


def _role_title(role: str | None) -> str | None:
    if not role:
        return None
    return c.ROLE_TITLES.get(role, role.replace("_", " ").title())


def _status_label(value: object) -> str:
    key = str(value)
    return STATUS_LABELS.get(key, key.replace("_", " ").capitalize())


def format_detail(row: AuditEvent) -> str:
    detail = row.detail if isinstance(row.detail, dict) else {}
    action = row.event.removeprefix("bianca.")
    parts: list[str] = []

    status_from = detail.get("status_from")
    status_to = detail.get("status_to")
    if status_from and status_to:
        parts.append(f"Status {_status_label(status_from)} → {_status_label(status_to)}")
    elif status_to:
        parts.append(f"Status: {_status_label(status_to)}")

    if sections := detail.get("sections"):
        if isinstance(sections, list):
            parts.append(
                "Changed " + ", ".join(SECTION_LABELS.get(str(s), str(s)) for s in sections)
            )
    if detail.get("category_from") and detail.get("category_to"):
        parts.append(f"Category {detail['category_from']} → {detail['category_to']}")
    elif detail.get("category_to"):
        parts.append(f"Category {detail['category_to']}")
    if role := _role_title(detail.get("role")):
        parts.append(role)
    if action == "reassigned" and (detail.get("from_name") or detail.get("to_name")):
        parts.append(f"{detail.get('from_name') or '—'} → {detail.get('to_name') or '—'}")
    elif detail.get("to_name"):
        parts.append(f"to {detail['to_name']}")
    if detail.get("approver"):
        parts.append(f"for {detail['approver']}")
    if detail.get("attachment_name"):
        parts.append(f"evidence {detail['attachment_name']}")
    if detail.get("filename"):
        parts.append(str(detail["filename"]))
    if detail.get("replaced"):
        parts.append(f"replaces {detail['replaced']}")
    if detail.get("section"):
        parts.append(f"section: {detail['section']}")
    if detail.get("tab") and action in ("comment_added", "monitoring_exported"):
        parts.append(f"tab: {detail['tab']}")
    if detail.get("renewal_of"):
        parts.append(f"renews {detail['renewal_of']}")
    if detail.get("draft_ref"):
        parts.append(f"draft {detail['draft_ref']}")
    if isinstance(detail.get("working_days"), int):
        parts.append(f"{detail['working_days']} working days waiting")
    if isinstance(detail.get("days_left"), int):
        days_left = detail["days_left"]
        parts.append(f"{-days_left} days overdue" if days_left < 0 else f"{days_left} days left")
    elif detail.get("kind") == "overdue":
        parts.append("Overdue")
    if renewal_date := detail.get("renewal_date"):
        parts.append(f"due {renewal_date}")
    if detail.get("via") == "email" and not action.startswith("email_"):
        parts.append("via email")
    if detail.get("backfilled"):
        parts.append("Earlier history")
    if note := detail.get("note"):
        parts.append(f"“{note}”")
    return " · ".join(parts)


def bianca_query(filters: BiancaAuditFilters):
    """Build filtered `AuditEvent` SQLAlchemy query for `bianca.*` activity."""
    query = (
        db.select(AuditEvent)
        .where(AuditEvent.event.like("bianca.%"))
        .order_by(AuditEvent.created_at.desc(), AuditEvent.id.desc())
    )
    if filters.group and (patterns := BIANCA_GROUPS.get(filters.group)):
        query = query.where(or_(*(AuditEvent.event.like(p) for p in patterns)))
    if filters.status and filters.status != "all":
        st = filters.status.strip().lower()
        status_col = AuditEvent.detail["status"].as_string()
        from_col = AuditEvent.detail["status_from"].as_string()
        to_col = AuditEvent.detail["status_to"].as_string()
        no_explicit = and_(to_col.is_(None), status_col.is_(None))
        if st == "changed":
            query = query.where(
                or_(
                    to_col.is_not(None),
                    and_(no_explicit, AuditEvent.event.in_(LEGACY_STATUS_EVENTS["changed"])),
                )
            )
        elif st == "returned":
            query = query.where(
                or_(
                    and_(from_col == "in_approval", to_col == "draft"),
                    AuditEvent.event.in_(LEGACY_STATUS_EVENTS["returned"]),
                )
            )
        elif st in LEGACY_STATUS_EVENTS:
            query = query.where(
                or_(
                    to_col == st,
                    and_(to_col.is_(None), status_col == st),
                    and_(no_explicit, AuditEvent.event.in_(LEGACY_STATUS_EVENTS[st])),
                )
            )
        else:
            query = query.where(or_(to_col == st, and_(to_col.is_(None), status_col == st)))
    if filters.event:
        clean = filters.event.removeprefix("bianca.")
        query = query.where(AuditEvent.event == f"bianca.{clean}")
    if filters.assessment_id is not None:
        query = query.where(
            or_(
                and_(
                    AuditEvent.target_type == "bianca_assessments",
                    AuditEvent.target_id == filters.assessment_id,
                ),
                AuditEvent.detail["assessment_id"].as_integer() == filters.assessment_id,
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
        matching = db.select(BiancaAssessment.id).where(
            or_(
                BiancaAssessment.ref_no.ilike(like),
                BiancaAssessment.org_group.ilike(like),
                BiancaAssessment.directorate.ilike(like),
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
                    AuditEvent.target_type == "bianca_assessments",
                    AuditEvent.target_id.in_(matching),
                ),
            )
        )
    return query


def _target_meta(
    row: AuditEvent, fallback_bia: BiancaAssessment | None = None
) -> tuple[str, str, str]:
    detail = row.detail if isinstance(row.detail, dict) else {}
    ref = detail.get("ref_no") or (fallback_bia.ref_no if fallback_bia else None)
    org_group = (
        detail.get("org_group")
        or detail.get("group")
        or (fallback_bia.org_group if fallback_bia else None)
    )
    directorate = detail.get("directorate") or (fallback_bia.directorate if fallback_bia else None)
    if not ref and row.event.startswith("bianca.settings"):
        org_group = org_group or "BIANCA Reminder & Escalation Settings"
    elif not ref and row.event.startswith("bianca.bcm_role"):
        org_group = org_group or "Operational BCM Roles"
    elif not ref and row.event == "bianca.monitoring_exported":
        org_group = org_group or "BIANCA Monitoring"
    return str(ref or "—"), str(org_group or "—"), str(directorate or "—")


def _actor_label(row: AuditEvent) -> tuple[str, str]:
    if row.actor is not None:
        return row.actor.display_name or row.actor.username, row.username or row.actor.username
    if row.username:
        return row.username, row.username
    return "BCM Tools (System)", "—"


def build_xlsx(
    rows: list[AuditEvent],
    filters: BiancaAuditFilters,
    *,
    printed_by: User | None = None,
    bia: BiancaAssessment | None = None,
) -> bytes:
    """Build a 2-sheet Excel Audit Trail report (`Summary` + `Audit Trail`)."""
    wb = Workbook()
    ws_sum = wb.active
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
    scope_label = (
        f"{bia.ref_no or f'BIA #{bia.id}'} — {bia.org_group or '—'}"
        if bia is not None
        else (f"BIA #{filters.assessment_id}" if filters.assessment_id else "All BIANCA Activity")
    )
    generated_at = _wib_str(now_utc()) + " WIB"
    printer = (printed_by.display_name or printed_by.username) if printed_by else "—"

    ws_sum.append(["BIANCA Audit Trail Report"])
    ws_sum["A1"].font = Font(bold=True, size=14, color="790008")
    ws_sum.append(
        [f"PT Bank CIMB Niaga Tbk · Business Continuity Management · Scope: {scope_label}"]
    )
    ws_sum["A2"].font = Font(size=10, color="475569")
    ws_sum.append([])

    meta_rows = [
        ("Filters applied", filters.describe(bia)),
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

    # Sheet 2: Detailed chronological events
    ws_log.views.sheetView[0].showGridLines = True
    ws_log.append(["BIANCA Audit Trail Log"])
    ws_log["A1"].font = Font(bold=True, size=13, color="790008")
    ws_log.append(
        [f"Filters: {filters.describe(bia)} · Exported {local_today().strftime('%d %b %Y')}"]
    )
    ws_log["A2"].font = Font(size=10, color="475569")
    ws_log.append([])

    columns = [
        ("#", "int"),
        ("Timestamp (WIB)", "text"),
        ("BIA Ref. No.", "text"),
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
        ref, org_group, directorate = _target_meta(row, bia)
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


class _AuditPdfDoc(BaseDocTemplate):
    def __init__(self, buffer, scope: str, generated: str):
        super().__init__(
            buffer,
            pagesize=report_pdf.PAGE,
            leftMargin=report_pdf.MARGIN,
            rightMargin=report_pdf.MARGIN,
            topMargin=report_pdf.MARGIN + 4,
            bottomMargin=report_pdf.MARGIN + 4,
            title=f"BIANCA Audit Trail Report · {scope}",
            author="PT Bank CIMB Niaga Tbk · BCM Tools",
            subject="BIANCA Audit Trail",
        )
        self.scope = scope
        self.generated = generated
        frame = Frame(
            report_pdf.MARGIN,
            report_pdf.MARGIN + 4,
            report_pdf.WIDTH,
            report_pdf.PAGE[1] - 2 * report_pdf.MARGIN - 8,
            id="body",
        )
        self.addPageTemplates([PageTemplate(id="page", frames=[frame], onPage=self._decorate)])

    def _decorate(self, canvas, doc):
        canvas.saveState()
        canvas.setFont("Helvetica-Bold", 7)
        canvas.setFillColor(colors.HexColor("#790008"))
        canvas.drawString(
            report_pdf.MARGIN,
            report_pdf.PAGE[1] - report_pdf.MARGIN + 2,
            "PT Bank CIMB Niaga Tbk · Business Continuity Management",
        )
        canvas.setFillColor(colors.red)
        canvas.drawRightString(
            report_pdf.PAGE[0] - report_pdf.MARGIN,
            report_pdf.PAGE[1] - report_pdf.MARGIN + 2,
            "CONFIDENTIAL",
        )
        canvas.setFillColor(colors.grey)
        canvas.setFont("Helvetica", 6)
        canvas.drawString(
            report_pdf.MARGIN,
            report_pdf.MARGIN - 2,
            f"BIANCA Audit Trail ({self.scope}) · Generated {self.generated}",
        )
        canvas.drawRightString(
            report_pdf.PAGE[0] - report_pdf.MARGIN,
            report_pdf.MARGIN - 2,
            "Proprietary of PT Bank CIMB Niaga Tbk · BCM Audit Log",
        )
        canvas.restoreState()


_ORG_BANNER_STYLE = ParagraphStyle(
    "audit_org_banner",
    fontName="Helvetica-Bold",
    fontSize=8.5,
    leading=11,
    textColor=colors.HexColor("#790008"),
)


def _pdf_header(title: str, scope: str) -> Table:
    text_block = [
        report_pdf._p("PT Bank CIMB Niaga Tbk · Business Continuity Management", _ORG_BANNER_STYLE),
        report_pdf._p(title, report_pdf.TITLE),
        report_pdf._p(scope, report_pdf.SUBTITLE),
    ]
    if LOGO_PATH.exists():
        logo = Image(str(LOGO_PATH), width=34, height=34)
        header = Table(
            [[logo, text_block]],
            colWidths=[44, report_pdf.WIDTH - 44],
        )
    else:
        header = Table([[text_block]], colWidths=[report_pdf.WIDTH])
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


def build_pdf(
    rows: list[AuditEvent],
    filters: BiancaAuditFilters,
    *,
    printed_by: User | None = None,
    bia: BiancaAssessment | None = None,
) -> bytes:
    """Build a landscape A4 PDF Audit Trail report styled consistently with BIANCA reports."""
    buffer = io.BytesIO()
    generated = _wib_str(now_utc()) + " WIB"
    scope = (
        f"{bia.ref_no or f'BIA #{bia.id}'} – {bia.org_group or '—'}"
        if bia is not None
        else (f"BIA #{filters.assessment_id}" if filters.assessment_id else "All BIANCA")
    )
    printer = (printed_by.display_name or printed_by.username) if printed_by else "—"
    limited = rows[:PDF_ROW_LIMIT]
    report_title = (
        f"BIANCA Audit Trail Report · {bia.ref_no}"
        if bia and bia.ref_no
        else "BIANCA Audit Trail Report"
    )

    doc = _AuditPdfDoc(buffer, scope, generated)
    story = [
        _pdf_header(report_title, scope),
        Spacer(1, 6),
        report_pdf._band("Report Metadata"),
        Spacer(1, 3),
        report_pdf._pairs(
            [
                ("Scope", scope),
                ("Filters applied", filters.describe(bia)),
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
        report_pdf._band("Activity Summary by Action"),
        Spacer(1, 3),
        report_pdf._grid(
            ["Action", "Count"],
            [
                [label, count]
                for label, count in Counter(action_label(r.event) for r in rows).most_common()
            ],
            [125, 30],
        ),
        Spacer(1, 8),
        report_pdf._band("Audit Events (Newest First)"),
        Spacer(1, 3),
        report_pdf._grid(
            ["When (WIB)", "BIA / Group", "Action", "Details", "Actor", "IP"],
            [
                [
                    _wib_str(row.created_at),
                    (f"{ref}\n{org_group}" if org_group != "—" else ref),
                    action_label(row.event),
                    format_detail(row) or "—",
                    actor_name,
                    row.ip or "—",
                ]
                for row in limited
                for ref, org_group, _ in (_target_meta(row, bia),)
                for actor_name, _ in (_actor_label(row),)
            ],
            [26, 38, 32, 62, 26, 18],
        ),
    ]
    doc.build(story, canvasmaker=report_pdf._NumberedCanvas)
    return buffer.getvalue()


def report_filename(
    ext: str,
    filters: BiancaAuditFilters,
    bia: BiancaAssessment | None = None,
) -> str:
    def slug(text: str | None) -> str:
        return re.sub(r"[^A-Za-z0-9]+", "-", text or "").strip("-")

    if filters.assessment_id is not None:
        ref_slug = slug(bia.ref_no if bia else None) or f"BIA-{filters.assessment_id}"
        grp_slug = slug(bia.org_group if bia else None)
        suffix = f"{ref_slug}_{grp_slug}" if grp_slug else ref_slug
        return f"BIANCA_Audit_Trail_{suffix}.{ext}"
    return f"BIANCA_Audit_Trail_{local_today().isoformat()}.{ext}"
