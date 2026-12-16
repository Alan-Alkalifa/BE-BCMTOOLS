"""A BIA as a PDF report: the whole of it, in the workbook's order.

Sign Off Page (with the Business Function Criticality), RA Questionnaire, then each business
function's Part 1 to Part 4, the notes under the tables, and where the approval stands. Laid out
like the SCCA report (services/scca/reports/pdf.py): landscape A4, a band per section.
"""

from __future__ import annotations

import io
import re
from datetime import UTC, datetime
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfgen.canvas import Canvas
from reportlab.platypus import (
    BaseDocTemplate,
    CondPageBreak,
    Frame,
    KeepTogether,
    PageBreak,
    PageTemplate,
    Paragraph,
    Spacer,
    Table,
    TableStyle,
)

from ...models import BiancaAssessment, BiancaFunction
from ..scca.workdays import local
from . import approval, assessments, config
from . import calculator as calc
from .export import _application_label, _location_label

MIME_TYPE = "application/pdf"
PAGE = landscape(A4)
MARGIN = 10 * mm
WIDTH = PAGE[0] - 2 * MARGIN

NAVY = colors.HexColor("#1F3864")
BAND = colors.HexColor("#A6192E")  # CIMB red, as the BIANCA pages
HEAD = colors.HexColor("#F2DCDB")
LIGHT = colors.HexColor("#F7F7F7")
GRID = colors.HexColor("#BFBFBF")
CATEGORY_COLOURS = {
    "Business Critical": colors.HexColor("#FF0000"),
    "Important": colors.HexColor("#FFC000"),
    "Others": colors.HexColor("#00B050"),
}


def _style(name: str, size: float = 7, bold: bool = False, **kw) -> ParagraphStyle:
    return ParagraphStyle(
        name,
        fontName="Helvetica-Bold" if bold else "Helvetica",
        fontSize=size,
        leading=size * 1.25,
        **kw,
    )


TEXT = _style("text")
BOLD = _style("bold", bold=True)
SMALL = _style("small", 6)
HEAD_TEXT = _style("head", 6.5, bold=True)
BAND_TEXT = _style("band", 9, bold=True, textColor=colors.white)
TITLE = _style("title", 13, bold=True, textColor=NAVY)
SUBTITLE = _style("subtitle", 10, bold=True, textColor=NAVY)


def _p(value: object, style: ParagraphStyle = TEXT) -> Paragraph:
    text = "—" if value is None or value == "" else str(value)
    return Paragraph(escape(text).replace("\n", "<br/>"), style)


def _yes_no(value: bool | None) -> str | None:
    return None if value is None else ("Yes" if value else "No")


def _idr(value) -> str | None:
    if value is None:
        return None
    try:
        return f"{float(value):,.0f}".replace(",", ".")
    except (TypeError, ValueError):
        return str(value)


def _when(value: datetime | None) -> str | None:
    return value.strftime("%d %b %Y %H:%M") if value else None


def _band(title: str) -> Table:
    table = Table([[_p(title, BAND_TEXT)]], colWidths=[WIDTH])
    table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, -1), BAND),
                ("TOPPADDING", (0, 0), (-1, -1), 3),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
            ]
        )
    )
    return table


def _pairs(rows: list[tuple[str, object]], columns: int = 2) -> Table:
    """Label / value pairs, `columns` pairs a row."""
    cells, line = [], []
    for label, value in rows:
        line += [_p(label, HEAD_TEXT), _p(value)]
        if len(line) == columns * 2:
            cells.append(line)
            line = []
    if line:
        cells.append(line + [""] * (columns * 2 - len(line)))
    label_w = 45 * mm if columns == 2 else 55 * mm
    value_w = (WIDTH - label_w * columns) / columns
    table = Table(cells, colWidths=[label_w, value_w] * columns)
    style = [
        ("GRID", (0, 0), (-1, -1), 0.4, GRID),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
    ]
    for col in range(0, columns * 2, 2):
        style.append(("BACKGROUND", (col, 0), (col, -1), LIGHT))
    table.setStyle(TableStyle(style))
    return table


def _grid(header: list[str], rows: list[list[object]], widths: list[float]) -> Table:
    scale = WIDTH / sum(widths)
    data = [[_p(h, HEAD_TEXT) for h in header]] + [
        [cell if isinstance(cell, Paragraph) else _p(cell) for cell in row] for row in rows
    ]
    if not rows:
        data.append([_p("None.")] + [""] * (len(header) - 1))
    table = Table(data, colWidths=[w * scale for w in widths], repeatRows=1)
    table.setStyle(
        TableStyle(
            [
                ("GRID", (0, 0), (-1, -1), 0.4, GRID),
                ("BACKGROUND", (0, 0), (-1, 0), HEAD),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ]
        )
    )
    return table


def _category(value: str | None) -> Paragraph:
    if not value:
        return _p(None)
    colour = CATEGORY_COLOURS.get(value)
    text_colour = "#FFFFFF" if value == "Business Critical" else "#000000"
    hex_bg = colour.hexval()[2:] if colour else "FFFFFF"
    return Paragraph(
        f'<font backColor="#{hex_bg}" color="{text_colour}">&nbsp;{escape(value)}&nbsp;</font>',
        TEXT,
    )


def _person(bia: BiancaAssessment, role: str) -> str:
    phones = " / ".join(
        p for p in (getattr(bia, f"{role}_phone"), getattr(bia, f"{role}_phone_2")) if p
    )
    parts = [
        getattr(bia, role),
        f"NIK {getattr(bia, f'{role}_nik')}" if getattr(bia, f"{role}_nik") else None,
        phones or None,
        getattr(bia, f"{role}_email"),
    ]
    return "\n".join(p for p in parts if p)


def _alternate(row) -> str:
    phones = " / ".join(p for p in (row.phone, row.phone_2) if p)
    parts = [row.name, f"NIK {row.nik}" if row.nik else None, phones or None, row.email]
    return "\n".join(p for p in parts if p)


def _location(bia: BiancaAssessment, side: str, cfg) -> str | None:
    label = _location_label(
        getattr(bia, f"{side}_location_id"), getattr(bia, f"{side}_location_mode"), cfg
    )
    floor = getattr(bia, f"{side}_floor")
    if label and floor and getattr(bia, f"{side}_location_mode") != "work_from_home":
        return f"{label}, floor {floor}"
    return label


# --- sections --------------------------------------------------------------------------------


def _sign_off(bia: BiancaAssessment, cfg) -> list:
    from .assessments import alternates_of

    alternates = alternates_of(bia)
    story = [_band("Sign Off Page"), Spacer(1, 3)]
    story.append(
        _pairs(
            [
                ("Directorate", bia.directorate),
                ("Sub directorate", bia.sub_directorate),
                ("Group", bia.org_group),
                ("Group description", bia.group_description),
                ("Main work location", _location(bia, "main", cfg)),
                ("Alternate work location", _location(bia, "alt", cfg)),
                ("Group recovery strategy", bia.recovery_strategy),
                ("BCM Coordinator", _person(bia, "bcm_coordinator")),
                *(
                    (
                        "Alternate BCM Coordinator" + (f" {number}" if len(alternates) > 1 else ""),
                        _alternate(row),
                    )
                    for number, row in enumerate(alternates, 1)
                ),
            ]
        )
    )
    story += [Spacer(1, 4), _p("Risk assessment", BOLD), Spacer(1, 2)]
    rows = [
        (
            "1. Have you considered business continuity in your risk assessment process?",
            _yes_no(bia.ra_considers_bc),
        ),
    ]
    if bia.ra_considers_bc:
        rows.append(("Tools used to identify and assess risk", bia.ra_tools))
    rows.append(
        (
            "2. Have you included business continuity controls in the risk score cards / "
            "profiling?",
            _yes_no(bia.ra_controls_included),
        )
    )
    if bia.ra_justification:
        rows.append(("Justification", bia.ra_justification))
    story.append(_pairs(rows, columns=1))
    story += [Spacer(1, 4), _p("Business function criticality", BOLD), Spacer(1, 2)]
    story.append(
        _grid(
            ["No.", "Business function", "Business function category", "MTD"],
            [
                [i, fn.name, _category(fn.category), fn.expected_mtd]
                for i, fn in enumerate(bia.functions, 1)
            ],
            [8, 90, 40, 30],
        )
    )
    return story


def _ra(bia: BiancaAssessment, cfg) -> list:
    counts = assessments.staff_counts(bia)
    notes = bia.personnel_notes or {"staff_others": bia.staff_others_note}
    rows = []
    for grade in cfg.GRADES:
        if not grade.get("active", True):
            continue
        label = grade["label"]
        note = notes.get(grade["code"]) if grade.get("requires_note") else None
        rows.append([label, counts.get(grade["code"], 0) or 0, note])
    rows.append([_p("Total", BOLD), _p(calc.total_staff(counts), BOLD), ""])
    from . import attachments

    org = attachments.org_structure(bia)
    story = [_band("RA Questionnaire"), Spacer(1, 3), _p("Number of personnel", BOLD)]
    story += [
        Spacer(1, 2),
        _grid(["Grade / ranking", "# of personnel", "Please specify"], rows, [60, 20, 90]),
    ]
    story += [
        Spacer(1, 4),
        _pairs(
            [
                ("Organisation structure", org.filename if org else "Not attached"),
                (
                    "Business Continuity Risk Assessment completed for the location",
                    _yes_no(bia.ra_completed),
                ),
            ]
        ),
    ]
    # Every organisation structure the BIA had (MoM 9 Dec: kept for audit).
    versions = attachments.org_structure_versions(bia)
    if versions:
        history: list[list[object]] = []
        for number, row in enumerate(versions, start=1):
            who = row.superseded_by.display_name if row.superseded_by else "—"
            if row.superseded_at is None:
                state = "Current"
            else:
                verb = "Removed" if row.superseded_reason == "removed" else "Replaced"
                state = f"{verb} by {who}, {_when(local(row.superseded_at))} WIB"
            uploader = row.uploaded_by.display_name if row.uploaded_by else "—"
            history.append(
                [
                    str(number),
                    row.filename,
                    f"{uploader}, {_when(local(row.created_at)) if row.created_at else '—'} WIB",
                    state,
                ]
            )
        story += [
            Spacer(1, 4),
            _p("Organisation structure history", BOLD),
            Spacer(1, 2),
            _grid(["#", "File", "Uploaded", "Status"], history, [8, 62, 50, 50]),
        ]
    return story


def _function(bia: BiancaAssessment, fn: BiancaFunction, number: int, cfg) -> list:
    story = [
        CondPageBreak(60 * mm),
        _band(f"Business function {number}: {fn.name}"),
        Spacer(1, 3),
    ]
    periods = list(cfg.PERIODS)
    loss = list(fn.loss or []) + [None] * len(periods)
    reg = list(fn.regulatory_scores or []) + [None] * len(periods)
    cust = list(fn.customer_scores or []) + [None] * len(periods)
    part1 = _grid(
        ["Part 1 · Impact assessment", *periods],
        [
            ["Cumulative financial loss (IDR)", *[_idr(v) for v in loss[: len(periods)]]],
            ["Regulatory impact (A) score", *reg[: len(periods)]],
            ["Customer service impact (B) score", *cust[: len(periods)]],
        ],
        [44] + [15] * len(periods),
    )
    story += [KeepTogether([part1]), Spacer(1, 2)]
    story.append(
        _pairs(
            [
                ("Suggested MTD", fn.suggested_mtd),
                ("Expected MTD", fn.expected_mtd),
                ("Business function category", fn.category),
                ("Planned capacity (%)", fn.planned_capacity),
            ]
        )
    )
    story += [Spacer(1, 4), _p("Part 2a · IT dependency", BOLD), Spacer(1, 2)]
    story.append(
        _grid(
            [
                "IT application system",
                "RTO",
                "RPO",
                "Workaround",
                "Backlog (hours)",
                "DAAT (hours)",
                "System usage",
                "Workaround critical gaps",
            ],
            [
                [
                    (_application_label(row) or "") + (" (Others)" if row.is_other else ""),
                    row.rto,
                    row.rpo,
                    row.workaround,
                    row.backlog_hours,
                    row.daat_hours,
                    row.system_usage,
                    row.gaps,
                ]
                for row in fn.it_dependencies
            ],
            [42, 14, 12, 14, 14, 14, 16, 50],
        )
    )
    for side, label in (("up", "Upstream"), ("down", "Downstream")):
        entries = [row for row in fn.dependencies if getattr(row, f"{side}_name")]
        story += [Spacer(1, 4), _p(f"Part 2b · {label}", BOLD), Spacer(1, 2)]
        story.append(
            _grid(
                [
                    label,
                    "Planned capacity (%)",
                    "Expected MTD",
                    "SLA",
                    "Outsourcing provider",
                    "Material services",
                    "Justification",
                ],
                [
                    [
                        getattr(row, f"{side}_name"),
                        getattr(row, f"{side}_capacity"),
                        getattr(row, f"{side}_mtd"),
                        getattr(row, f"{side}_sla"),
                        getattr(row, f"{side}_outsourced"),
                        getattr(row, f"{side}_material"),
                        getattr(row, f"{side}_justification"),
                    ]
                    for row in entries
                ],
                [36, 16, 16, 16, 14, 14, 60],
            )
        )
    story += [Spacer(1, 4), _p("Part 3 · Recovery strategies", BOLD), Spacer(1, 2)]
    story.append(
        _pairs(
            [
                ("Total staff strength", fn.total_staff),
                ("Staff required for the planned capacity", fn.staff_required),
                ("Expected recovery level (%)", fn.recovery_level),
                ("Recommended alternate site strategy", fn.alt_site_strategy),
                ("Prioritization recovery strategy", fn.prioritization_strategy),
                ("Outstanding recovery strategy", fn.outstanding_strategy),
                ("Current BCP seats in place", fn.seats_current),
                ("BCP seats required after the BIA", fn.seats_required),
                (
                    "PC / Phone / Fax / Copier",
                    " / ".join(
                        str(v if v is not None else "—")
                        for v in (fn.res_pc, fn.res_phone, fn.res_fax, fn.res_copier)
                    ),
                ),
                ("Other resources", fn.res_others),
                ("Vital records", fn.vital_record),
                ("Vital records location", fn.vital_record_location),
            ]
        )
    )
    story += [Spacer(1, 4), _p("Part 4 · Critical timings", BOLD), Spacer(1, 2)]
    story.append(
        _pairs(
            [
                ("Brief description", fn.description),
                ("Frequency", fn.frequency),
                ("Critical timings", fn.critical_timings),
                ("Activity performed at the critical timings", fn.critical_activity),
            ]
        )
    )
    return story


def _notes(bia: BiancaAssessment) -> list:
    rows = [
        ("Formula for calculating potential financial loss", bia.loss_formula),
        ("Justification of the regulatory scores", bia.justification_regulatory),
        ("Justification of the customer scores", bia.justification_customer),
        ("Justification of an RTO equal to or longer than the MTD", bia.justification_rto),
        (
            "Justification of a lower capacity or a longer MTD (Part 2b)",
            bia.justification_dependency,
        ),
    ]
    return [CondPageBreak(40 * mm), _band("Notes for all functions"), Spacer(1, 3), _pairs(rows, 1)]


def _approval(bia: BiancaAssessment) -> list:
    status = {
        "draft": "Draft",
        "in_approval": "In approval",
        "final": "Final",
        "cancelled": "Cancelled",
    }.get(bia.status, bia.status)
    rows = [
        [
            row["title"],
            row["name"],
            row["designation"],
            {
                "pending": "Waiting",
                "approved": "Approved",
                "rejected": "Returned",
                "closed": "Closed",
            }.get(row["status"], row["status"] or "Not started"),
            (row["decided_at"] or "")[:16].replace("T", " ") or None,
            row["decision_note"],
        ]
        for row in approval.signoff_rows(bia)
    ]
    return [
        CondPageBreak(40 * mm),
        _band(f"Approval · {status}"),
        Spacer(1, 3),
        _grid(
            ["Step", "Signer", "Designation", "Status", "Decided (UTC)", "Note"],
            rows,
            [30, 34, 34, 18, 22, 60],
        ),
    ]


class _NumberedCanvas(Canvas):
    """Draws "Page n of N" once the page count is known."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._pages: list[dict] = []

    def showPage(self):  # noqa: N802 (ReportLab API)
        self._pages.append(dict(self.__dict__))
        self._startPage()

    def save(self):
        total = len(self._pages)
        for state in self._pages:
            self.__dict__.update(state)
            self.setFont("Helvetica", 6)
            self.setFillColor(colors.grey)
            self.drawCentredString(PAGE[0] / 2, MARGIN - 2, f"Page {self._pageNumber} of {total}")
            super().showPage()
        super().save()


class _Document(BaseDocTemplate):
    def __init__(self, buffer, bia: BiancaAssessment, generated: str):
        super().__init__(
            buffer,
            pagesize=PAGE,
            leftMargin=MARGIN,
            rightMargin=MARGIN,
            topMargin=MARGIN + 4,
            bottomMargin=MARGIN + 4,
            title=f"BIA {bia.ref_no or ''} - {bia.org_group or ''}".strip(" -"),
            author="BCM Tools",
            subject="Business Impact Analysis",
        )
        self.bia = bia
        self.generated = generated
        frame = Frame(MARGIN, MARGIN + 4, WIDTH, PAGE[1] - 2 * MARGIN - 8, id="body")
        self.addPageTemplates([PageTemplate(id="page", frames=[frame], onPage=self._decorate)])

    def _decorate(self, canvas, doc):
        canvas.saveState()
        canvas.setFont("Helvetica-Bold", 7)
        canvas.setFillColor(colors.red)
        canvas.drawRightString(PAGE[0] - MARGIN, PAGE[1] - MARGIN + 2, "CONFIDENTIAL")
        canvas.setFillColor(colors.grey)
        canvas.setFont("Helvetica", 6)
        left = f"{self.bia.ref_no or 'BIA draft'} · {self.bia.org_group or ''}"
        canvas.drawString(MARGIN, MARGIN - 2, f"{left} · Generated {self.generated}")
        canvas.drawRightString(PAGE[0] - MARGIN, MARGIN - 2, "Proprietary of BCM · BIA ver 2.4")
        canvas.restoreState()


def build_pdf(bia: BiancaAssessment) -> bytes:
    cfg = config.load(bia)
    buffer = io.BytesIO()
    generated = datetime.now(UTC).strftime("%d %b %Y %H:%M UTC")
    doc = _Document(buffer, bia, generated)
    story = [
        _p(f"Business Impact Analysis · {bia.ref_no or 'Draft'}", TITLE),
        Spacer(1, 2),
        _p(
            " · ".join(
                x
                for x in (
                    bia.org_group,
                    {
                        "draft": "Draft",
                        "in_approval": "In approval",
                        "final": "Final",
                        "cancelled": "Cancelled",
                    }.get(bia.status, bia.status),
                    f"Final {_when(bia.finalised_at)}" if bia.finalised_at else None,
                    f"Configuration {cfg.code}",
                )
                if x
            ),
            SUBTITLE,
        ),
        Spacer(1, 6),
        *_sign_off(bia, cfg),
        PageBreak(),
        *_ra(bia, cfg),
    ]
    for number, fn in enumerate(bia.functions, 1):
        story += [PageBreak(), *_function(bia, fn, number, cfg)]
    story += [Spacer(1, 6), *_notes(bia), Spacer(1, 6), *_approval(bia)]
    doc.build(story, canvasmaker=_NumberedCanvas)
    return buffer.getvalue()


def filename(bia: BiancaAssessment) -> str:
    def slug(text: str | None) -> str:
        return re.sub(r"[^A-Za-z0-9]+", "-", text or "").strip("-")

    name = f"BIA_{slug(bia.ref_no) or bia.id}"
    if bia.org_group:
        name += f"_{slug(bia.org_group)}"
    return f"{name}.pdf"
