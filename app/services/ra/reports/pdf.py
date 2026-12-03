"""PDF report of an RA, laid out like the printed workbook.

Pages follow the workbook: LRP (front) with Sections A and B and the sign-off boxes, the Section
D questionnaire, the risk summary and heat maps, then the location continuity plan (occupants
with their continuity strategy, the recovery team and the call tree) and the sign-off history.
RA Branch has the same pages with the branch questionnaire (one risk per hazard) and only the
residual heat map.
"""

from __future__ import annotations

import io
import math
import zipfile
from functools import cache
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen.canvas import Canvas
from reportlab.platypus import (
    BaseDocTemplate,
    CondPageBreak,
    Frame,
    Image,
    KeepTogether,
    PageBreak,
    PageTemplate,
    Paragraph,
    Spacer,
    Table,
    TableStyle,
)

from ....models import RaAssessment
from .context import (
    CALL_TREE_LABELS,
    CONTACT_LABELS,
    RECOVERY_TEAM_LABELS,
    ReportData,
    build_report_data,
    day_text,
    wib,
)
from .excel import TEMPLATE_FILES, TEMPLATES

MIME_TYPE = "application/pdf"
PAGE = landscape(A4)
MARGIN = 10 * mm
WIDTH = PAGE[0] - 2 * MARGIN
DIAGRAM_HEIGHT = 290

RED = colors.HexColor("#C00000")
PINK = colors.HexColor("#F2DCDB")
BLUE = colors.HexColor("#4472C4")
NAVY = colors.HexColor("#1F3864")
GRID = colors.HexColor("#A6A6A6")
LIGHT = colors.HexColor("#F2F2F2")
GREY = colors.HexColor("#808080")
# The heat-map colours of the workbook.
LEVEL_COLOURS = {
    "High": colors.HexColor("#FF0000"),
    "Medium": colors.HexColor("#FFC000"),
    "Low": colors.HexColor("#92D050"),
}
LEVEL_TEXT = {"High": colors.white}


def _style(name: str, size: float = 6.5, bold: bool = False, **kw) -> ParagraphStyle:
    return ParagraphStyle(
        name,
        fontName="Helvetica-Bold" if bold else "Helvetica",
        fontSize=size,
        leading=size * 1.22,
        **kw,
    )


TEXT = _style("text")
SMALL = _style("small", 5.6)
TINY = _style("tiny", 5)
BOLD = _style("bold", bold=True)
SMALL_BOLD = _style("small_bold", 5.6, bold=True)
HEAD = _style("head", 6, bold=True, alignment=TA_CENTER, textColor=colors.white)
Q_HEAD = _style("q_head", 5, bold=True, alignment=TA_CENTER, textColor=colors.white)
BAND = _style("band", 7.5, bold=True, textColor=colors.white)
TITLE = _style("title", 13, bold=True, alignment=TA_CENTER)
LABEL = _style("label", 7, bold=True, alignment=TA_CENTER)
VALUE = _style("value", 7.5)
CENTER = _style("center", 6.5, alignment=TA_CENTER)
CENTER_BOLD = _style("center_bold", 6.5, bold=True, alignment=TA_CENTER)
NOTE = _style("note", 6, textColor=RED, bold=True)

BASE_STYLE = [
    ("GRID", (0, 0), (-1, -1), 0.4, GRID),
    ("VALIGN", (0, 0), (-1, -1), "TOP"),
    ("LEFTPADDING", (0, 0), (-1, -1), 2),
    ("RIGHTPADDING", (0, 0), (-1, -1), 2),
    ("TOPPADDING", (0, 0), (-1, -1), 1.5),
    ("BOTTOMPADDING", (0, 0), (-1, -1), 1.5),
]


def _p(text: object, style: ParagraphStyle = TEXT) -> Paragraph:
    content = escape("" if text is None else str(text)).replace("\n", "<br/>")
    return Paragraph(content, style)


def _band(text: str) -> Table:
    table = Table([[_p(text, BAND)]], colWidths=[WIDTH])
    table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, -1), RED),
                ("TOPPADDING", (0, 0), (-1, -1), 1.5),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 1.5),
            ]
        )
    )
    return table


def _rating_text(value) -> str:
    return "" if value is None else str(value)


@cache
def _logo(kind: str) -> bytes | None:
    """The logo of the workbook's front sheet."""
    with zipfile.ZipFile(TEMPLATES / TEMPLATE_FILES[kind]) as archive:
        for name in archive.namelist():
            if name.startswith("xl/media/") and name.endswith((".jpeg", ".jpg")):
                return archive.read(name)
    return None


def build_pdf(assessment: RaAssessment) -> bytes:
    return render_pdf(build_report_data(assessment))


def render_pdf(data: ReportData) -> bytes:
    buffer = io.BytesIO()
    doc = _Document(buffer, data)
    story = [
        *_front(data),
        PageBreak(),
        *_questionnaire(data),
        PageBreak(),
        *_summary(data),
        PageBreak(),
        *_continuity(data),
        *_history(data),
    ]
    doc.build(story, canvasmaker=_NumberedCanvas)
    return buffer.getvalue()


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
    def __init__(self, buffer, data: ReportData):
        super().__init__(
            buffer,
            pagesize=PAGE,
            leftMargin=MARGIN,
            rightMargin=MARGIN,
            topMargin=MARGIN + 4,
            bottomMargin=MARGIN + 4,
            title=f"Risk Assessment {data.ref_no} - {data.location_name}",
            author="BCM Tools",
            subject="Risk Assessment (RA) / Location Risk Profile (LRP) Scorecard",
        )
        self.data = data
        frame = Frame(MARGIN, MARGIN + 4, WIDTH, PAGE[1] - 2 * MARGIN - 8, id="body")
        self.addPageTemplates([PageTemplate(id="page", frames=[frame], onPage=self._decorate)])

    def _decorate(self, canvas, doc):
        data = self.data
        canvas.saveState()
        canvas.setFont("Helvetica-Bold", 7)
        canvas.setFillColor(colors.black)
        canvas.drawRightString(PAGE[0] - MARGIN, PAGE[1] - MARGIN + 2, "CONFIDENTIAL")
        if data.status != "approved":
            canvas.setFillColor(RED)
            canvas.drawString(
                MARGIN,
                PAGE[1] - MARGIN + 2,
                f"{data.status_label.upper()} - not yet approved by every signer",
            )
        canvas.setFillColor(colors.grey)
        canvas.setFont("Helvetica", 6)
        generated = f"{wib(data.generated_at):%d-%b-%Y %H:%M} WIB"
        canvas.drawString(
            MARGIN, MARGIN - 2, f"{data.ref_no} · {data.location_name} · Generated {generated}"
        )
        canvas.drawRightString(
            PAGE[0] - MARGIN, MARGIN - 2, f"BCM Tools · Formula {data.formula_code}"
        )
        canvas.restoreState()


# --- LRP (front) -----------------------------------------------------------------------------


def _title(data: ReportData) -> Table:
    logo = _logo(data.kind)
    image = ""
    if logo:
        reader = ImageReader(io.BytesIO(logo))
        width, height = reader.getSize()
        image = Image(io.BytesIO(logo), width=110, height=110 * height / width)
    table = Table(
        [
            [
                image,
                _p("Risk Assessment (RA)/Location Risk Profile (LRP) Scorecard", TITLE),
                _p("Lampiran D.1", BOLD),
            ]
        ],
        colWidths=[130, WIDTH - 210, 80],
    )
    table.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "MIDDLE")]))
    return table


def _front(data: ReportData) -> list:
    branch = data.single_risk
    place = "Nama Cabang" if branch else "Nama Gedung Kerja"
    rows = [
        [
            _p(place, LABEL),
            _p(data.location_name, VALUE),
            _p("Alamat", LABEL),
            _p(data.location_address, VALUE),
        ],
    ]
    if branch:
        rows.append([_p("Nama Region Cabang", LABEL), _p(data.region, VALUE), "", ""])
    rows.append(
        [
            _p(
                "BOSM" if branch else "Location Incident Coordinator (LIC)",
                LABEL,
            ),
            _p(_person(data.lic_name, data.lic_phone), VALUE),
            _p(
                "NRSOH / Alt." if branch else "Location Incident Commander (LICOM)/ Alt.",
                LABEL,
            ),
            _p(_person(data.licom_name, data.licom_phone), VALUE),
        ]
    )
    widths = [120, WIDTH / 2 - 120, 120, WIDTH / 2 - 120]
    section_a = Table(rows, colWidths=widths)
    style = [
        *BASE_STYLE,
        ("BACKGROUND", (0, 0), (0, -1), PINK),
        ("BACKGROUND", (2, 0), (2, -1), PINK),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
    ]
    if branch:
        style.append(("SPAN", (1, 1), (3, 1)))
    section_a.setStyle(TableStyle(style))

    meta = _p(
        f"Ref. {data.ref_no} · RA period {data.period_year} · Reason {data.reason or '-'}"
        f" · Assessment date "
        f"{day_text(data.assessment_date) or '-'} · Renewal due {day_text(data.due_date) or '-'}"
        f" · Status {data.status_label} · {data.rated} of {data.total} hazards rated",
        SMALL,
    )
    story = [
        _title(data),
        Spacer(0, 4),
        _band("Section A : Profil Lokasi Gedung"),
        Spacer(0, 3),
        section_a,
        Spacer(0, 2),
        meta,
        Spacer(0, 6),
        _signoff_table(data),
        Spacer(0, 8),
        _band("Section B : Nomor Telepon Penting"),
        Spacer(0, 3),
        *_profile_note(data),
        _contacts_table(data),
        Spacer(0, 2),
        _p("Note: *Data Floor Warden dapat mengalami perubahan sewaktu-waktu", SMALL),
    ]
    return story


def _person(name: str | None, phone: str | None) -> str:
    if not name and not phone:
        return ""
    return f"{name or ''} HP: {phone}" if phone else name or ""


def _signoff_table(data: ReportData) -> Table:
    statement = data.signoff_statement or ""
    boxes = []
    for signoff in data.signoffs:
        lines = [f"<b>{escape(signoff.heading)},</b>"]
        if signoff.skipped:
            lines.append('<font color="#595959">Not required</font>')
        elif signoff.stamp_lines:
            stamp = "<br/>".join(escape(line) for line in signoff.stamp_lines)
            lines.append(f'<font color="#1F3864">{stamp}</font>')
        elif signoff.is_current:
            lines.append('<font color="#C00000">Waiting for this sign-off</font>')
        else:
            lines.append("<br/>")
        if signoff.comment:
            lines.append(f"<i>Comment: {escape(signoff.comment)}</i>")
        lines.append("_____________________________")
        lines.append(f"Name: {escape(signoff.name or '')}")
        lines.append(f"Designation: {escape(signoff.designation or signoff.role_title)}")
        lines.append(f"Date: {escape(day_text(signoff.signed_on))}")
        boxes.append(Paragraph("<br/>".join(lines), TEXT))
    width = (WIDTH - 120) / len(boxes)
    table = Table(
        [
            [_p("Kertas Kerja Risk Assessment Sign-off", LABEL), _p(statement, SMALL)]
            + [""] * (len(boxes) - 1),
            ["", *boxes],
        ],
        colWidths=[120] + [width] * len(boxes),
    )
    table.setStyle(
        TableStyle(
            [
                *BASE_STYLE,
                ("SPAN", (0, 0), (0, 1)),
                ("SPAN", (1, 0), (-1, 0)),
                ("BACKGROUND", (0, 0), (0, -1), PINK),
                ("VALIGN", (0, 0), (0, -1), "MIDDLE"),
            ]
        )
    )
    return table


def _contacts_table(data: ReportData) -> Table:
    rows = [
        [
            _p(text, HEAD)
            for text in ("Kontak", "Nama", "No. HP / Tel", "Nama Group", "Lantai", "Alamat")
        ]
    ]
    for kind, label in CONTACT_LABELS.items():
        contacts = data.contacts_of(kind)
        if not contacts and kind in ("other",):
            continue
        for index, contact in enumerate(contacts or [None], 1):
            rows.append(
                [
                    _p(f"{label} {index}" if contacts else label, SMALL_BOLD),
                    _p(contact.name if contact else "-", SMALL),
                    _p(contact.phone if contact else "", SMALL),
                    _p(contact.group_name if contact else "", SMALL),
                    _p(contact.floor if contact else "", SMALL),
                    _p(contact.address if contact else "", SMALL),
                ]
            )
    widths = [80, 150, 120, 120, 50]
    widths.append(WIDTH - sum(widths))
    table = Table(rows, colWidths=widths, repeatRows=1)
    table.setStyle(
        TableStyle(
            [
                *BASE_STYLE,
                ("BACKGROUND", (0, 0), (-1, 0), BLUE),
                ("BACKGROUND", (0, 1), (0, -1), PINK),
            ]
        )
    )
    return table


# --- Section D -------------------------------------------------------------------------------


def _questionnaire(data: ReportData) -> list:
    story = [_band("Section D : Kuesioner Risk Assessment Location"), Spacer(0, 4)]
    story.append(_branch_table(data) if data.single_risk else _head_office_table(data))
    if data.risk_summary_note:
        note = escape(data.risk_summary_note).replace("\n", "<br/>")
        story += [Spacer(0, 4), Paragraph(f"<b>Risk Summary</b><br/>{note}", SMALL)]
    return story


def _level_cell(level: str | None, rated: bool) -> tuple[Paragraph, list]:
    if level is None:
        return _p("N/A" if rated else "-", CENTER), []
    style = CENTER_BOLD
    if level in LEVEL_TEXT:
        style = _style(
            f"level_{level}", 6.5, bold=True, alignment=TA_CENTER, textColor=LEVEL_TEXT[level]
        )
    return _p(level, style), [LEVEL_COLOURS[level]]


def _head_office_table(data: ReportData) -> Table:
    head_1 = [
        "No.",
        "Tipe Ancaman (Types of Hazard)",
        "PROBABILITY",
        "",
        "Prob. Rating",
        "GROSS IMPACT",
        "",
        "",
        "",
        "Impact Rating",
        "Gross Risk",
        "Existing Mitigation Measures",
        "Prob. Rating (after mitigation)",
        "IMPACT (AFTER MITIGATION)",
        "",
        "",
        "",
        "Impact Rating (after)",
        "Residual Risk",
        "Action Plan (If Any)",
    ]
    head_2 = [
        "",
        "",
        "Hist.",
        "Prob. Occur.",
        "",
        "Monetary",
        "Human",
        "Reput.",
        "Infra.",
        "",
        "",
        "",
        "",
        "Monetary",
        "Human",
        "Reput.",
        "Infra.",
        "",
        "",
        "",
    ]
    widths = [16, 82, 26, 28, 26, 28, 24, 30, 24, 26, 34, 150, 34, 28, 24, 30, 24, 30, 34]
    widths.append(WIDTH - sum(widths))
    rows = [[_p(t, Q_HEAD) for t in head_1], [_p(t, Q_HEAD) for t in head_2]]
    style = [
        *BASE_STYLE,
        ("BACKGROUND", (0, 0), (10, 1), RED),
        ("BACKGROUND", (11, 0), (-1, 1), BLUE),
        ("VALIGN", (0, 0), (-1, 1), "MIDDLE"),
    ]
    for first, last in (
        (0, 0),
        (1, 1),
        (4, 4),
        (9, 9),
        (10, 10),
        (11, 11),
        (12, 12),
        (17, 17),
        (18, 18),
        (19, 19),
    ):
        style.append(("SPAN", (first, 0), (last, 1)))
    style += [("SPAN", (2, 0), (3, 0)), ("SPAN", (5, 0), (8, 0)), ("SPAN", (13, 0), (16, 0))]
    for category, hazards in data.categories:
        index = len(rows)
        rows.append([_p(category, SMALL_BOLD)] + [""] * 19)
        style += [("SPAN", (0, index), (-1, index)), ("BACKGROUND", (0, index), (-1, index), LIGHT)]
        for hazard in hazards:
            result = hazard.result
            gross, gross_bg = _level_cell(result.gross_level, result.is_rated)
            residual, residual_bg = _level_cell(result.residual_level, result.is_rated)
            index = len(rows)
            rows.append(
                [
                    _p(hazard.no, CENTER),
                    _p(hazard.name, SMALL),
                    *[
                        _p(_rating_text(hazard.value(n)), CENTER)
                        for n in ("historical", "probability")
                    ],
                    _p(_combined(result.gross_probability), CENTER_BOLD),
                    *[
                        _p(_rating_text(hazard.value(n)), CENTER)
                        for n in ("monetary", "human", "reputation", "infrastructure")
                    ],
                    _p(_combined(result.gross_impact), CENTER_BOLD),
                    gross,
                    _p(hazard.mitigation, TINY),
                    _p(_rating_text(hazard.value("residual_probability")), CENTER_BOLD),
                    *[
                        _p(_rating_text(hazard.value(f"residual_{n}")), CENTER)
                        for n in ("monetary", "human", "reputation", "infrastructure")
                    ],
                    _p(_combined(result.residual_impact), CENTER_BOLD),
                    residual,
                    _p(hazard.action_text, TINY),
                ]
            )
            for column in (4, 9, 12, 17):
                style.append(("BACKGROUND", (column, index), (column, index), LIGHT))
            for column, background in ((10, gross_bg), (18, residual_bg)):
                if background:
                    style.append(("BACKGROUND", (column, index), (column, index), background[0]))
    table = Table(rows, colWidths=widths, repeatRows=2, splitByRow=True)
    table.setStyle(TableStyle(style))
    return table


def _branch_table(data: ReportData) -> Table:
    head_1 = [
        "No.",
        "Type of Hazard (Tipe Ancaman)",
        "PROBABILITY",
        "",
        "Prob. Rating",
        "IMPACT (AFTER MITIGATION)",
        "",
        "",
        "",
        "Impact Rating",
        "Existing Mitigation Measures",
        "Action Plan (If Any)",
        "Risk Coordinate",
        "Risk Rating",
    ]
    head_2 = [
        "",
        "",
        "Hist.",
        "Prob. Occur.",
        "",
        "Monetary",
        "Human",
        "Reput.",
        "Infra.",
        "",
        "",
        "",
        "",
        "",
    ]
    widths = [16, 110, 30, 32, 30, 32, 28, 34, 28, 32, 230, 0, 40, 40]
    widths[11] = WIDTH - sum(widths)
    rows = [[_p(t, Q_HEAD) for t in head_1], [_p(t, Q_HEAD) for t in head_2]]
    style = [
        *BASE_STYLE,
        ("BACKGROUND", (0, 0), (-1, 1), BLUE),
        ("BACKGROUND", (12, 0), (-1, 1), RED),
        ("VALIGN", (0, 0), (-1, 1), "MIDDLE"),
    ]
    for column in (0, 1, 4, 9, 10, 11, 12, 13):
        style.append(("SPAN", (column, 0), (column, 1)))
    style += [("SPAN", (2, 0), (3, 0)), ("SPAN", (5, 0), (8, 0))]
    for category, hazards in data.categories:
        index = len(rows)
        rows.append([_p(category, SMALL_BOLD)] + [""] * 13)
        style += [("SPAN", (0, index), (-1, index)), ("BACKGROUND", (0, index), (-1, index), LIGHT)]
        for hazard in hazards:
            result = hazard.result
            level, background = _level_cell(result.residual_level, result.is_rated)
            coordinate = (
                f"{result.residual_probability},{result.residual_impact}"
                if result.residual_level
                else "-"
            )
            index = len(rows)
            rows.append(
                [
                    _p(hazard.no, CENTER),
                    _p(hazard.name, SMALL),
                    *[
                        _p(_rating_text(hazard.value(n)), CENTER)
                        for n in ("historical", "probability")
                    ],
                    _p(_combined(result.residual_probability), CENTER_BOLD),
                    *[
                        _p(_rating_text(hazard.value(f"residual_{n}")), CENTER)
                        for n in ("monetary", "human", "reputation", "infrastructure")
                    ],
                    _p(_combined(result.residual_impact), CENTER_BOLD),
                    _p(hazard.mitigation, TINY),
                    _p(hazard.action_text, TINY),
                    _p(coordinate, CENTER),
                    level,
                ]
            )
            for column in (4, 9):
                style.append(("BACKGROUND", (column, index), (column, index), LIGHT))
            if background:
                style.append(("BACKGROUND", (13, index), (13, index), background[0]))
    table = Table(rows, colWidths=widths, repeatRows=2, splitByRow=True)
    table.setStyle(TableStyle(style))
    return table


def _combined(value: int | None) -> str:
    """A computed rating: 0 when every input is N/A, empty while one is missing."""
    return "" if value is None else str(value)


# --- Risk summary and heat maps --------------------------------------------------------------


def _summary(data: ReportData) -> list:
    summary = Table(
        [[_p("RISK SUMMARY", BOLD)], [_p(data.risk_summary(), TEXT)]], colWidths=[WIDTH]
    )
    summary.setStyle(TableStyle([*BASE_STYLE, ("BACKGROUND", (0, 0), (-1, 0), LIGHT)]))
    maps = [("RESIDUAL RISK ASSESSMENT MATRIX", "residual")]
    if not data.single_risk:
        maps.insert(0, ("GROSS RISK ASSESSMENT MATRIX", "gross"))
    width = (WIDTH - 10 * (len(maps) - 1)) / len(maps)
    cells = [_heat_map(data, title, prefix, width) for title, prefix in maps]
    row = Table([cells], colWidths=[width] * len(cells))
    row.setStyle(
        TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 0)])
    )
    legend = Table(
        [
            [_p("Risk Ratings Legend:", SMALL_BOLD)]
            + [_p(f"{level} Risk", CENTER_BOLD) for level in ("High", "Medium", "Low")]
        ],
        colWidths=[80, 60, 60, 60],
    )
    legend.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (index, 0), (index, 0), LEVEL_COLOURS[level])
                for index, level in ((1, "High"), (2, "Medium"), (3, "Low"))
            ]
            + [("TEXTCOLOR", (1, 0), (1, 0), colors.white)]
        )
    )
    return [
        _band("Risk Summary and Risk Heat Map"),
        Spacer(0, 4),
        summary,
        Spacer(0, 8),
        KeepTogether([row, Spacer(0, 4), legend]),
    ]


def _heat_map(data: ReportData, title: str, prefix: str, width: float) -> Table:
    cells = data.heat_maps.get(prefix, {})
    side = (width - 70) / 5
    rows = [[_p(title, BOLD)] + [""] * 6]
    heights: list[float] = [14]
    style = [
        ("SPAN", (0, 0), (-1, 0)),
        ("SPAN", (0, 1), (0, 5)),
        ("ALIGN", (0, 0), (-1, -1), "CENTER"),
        ("VALIGN", (0, 1), (-1, -1), "MIDDLE"),
    ]
    for probability in range(5, 0, -1):
        index = len(rows)
        row = [
            _p("PROBABILITY", SMALL_BOLD) if probability == 5 else "",
            _p(probability, CENTER_BOLD),
        ]
        lines = 1
        for impact in range(1, 6):
            level = data.matrix.get((probability, impact))
            names = [data.short_names[code] for code in cells.get((probability, impact), [])]
            text = ", ".join(names)
            colour = LEVEL_TEXT.get(level, colors.black)
            row.append(_p(text, _style(f"heat_{level}", 5, textColor=colour, alignment=TA_CENTER)))
            if text:
                lines = max(lines, math.ceil(len(text) * 2.6 / max(side - 6, 10)))
            column = 1 + impact
            if level:
                style.append(("BACKGROUND", (column, index), (column, index), LEVEL_COLOURS[level]))
            style.append(("BOX", (column, index), (column, index), 0.6, colors.white))
        rows.append(row)
        heights.append(max(side * 0.55, lines * 6.2 + 8))
    rows.append(["", ""] + [_p(i, CENTER_BOLD) for i in range(1, 6)])
    rows.append(["", "", _p("IMPACT", CENTER_BOLD), "", "", "", ""])
    heights += [12, 12]
    style.append(("SPAN", (2, len(rows) - 1), (-1, len(rows) - 1)))
    table = Table(rows, colWidths=[56, 14] + [side] * 5, rowHeights=heights)
    table.setStyle(TableStyle(style))
    return table


# --- Location continuity plan ----------------------------------------------------------------


def _yes_no(value: bool | None, yes: str = "Ya", no: str = "Tidak") -> str:
    return "" if value is None else yes if value else no


def _profile_note(data: ReportData) -> list:
    """An approved RA shows the building profile kept at its final approval: say so."""
    if data.profile_as_of is None:
        return []
    when = day_text(wib(data.profile_as_of))
    return [_p(f"As at the final approval on {when}.", TINY), Spacer(0, 2)]


def _continuity(data: ReportData) -> list:
    story: list = [
        _band("Section C: Profil Unit Kerja Pengguna Gedung"),
        Spacer(0, 3),
        *_profile_note(data),
    ]
    head = [
        "Lantai",
        "Nama Direktorat",
        "Nama Unit",
        "Jumlah Karyawan",
        "Jumlah Karyawan Disabilitas",
        "Wanita Hamil (Jumlah)",
        "Due Dates",
        "Bekerja dalam Shift (Yes/No)",
        "Jika Ya, Sebutkan Waktu Shift",
        "Nama Perusahaan",
    ]
    rows = [
        [
            _p(unit.floor, SMALL),
            _p(unit.directorate, SMALL),
            _p(unit.unit_name, SMALL),
            _p(unit.employee_count, CENTER),
            _p(unit.disabled_count, CENTER),
            _p(unit.pregnant_count, CENTER),
            _p(unit.pregnant_due_dates, SMALL),
            _p(_yes_no(unit.shift_work), CENTER),
            _p(unit.shift_times, SMALL),
            _p(unit.company, SMALL),
        ]
        for unit in data.occupants
    ]
    total = sum(unit.employee_count or 0 for unit in data.occupants)
    rows.append([_p("TOTAL", SMALL_BOLD), "", "", _p(total, CENTER_BOLD)] + [""] * 6)
    story.append(_table(head, rows, [40, 120, 170, 50, 55, 50, 70, 55, 70], total_row=True))
    story += [
        Spacer(0, 8),
        CondPageBreak(120),
        _band("Section F: Strategi Keberlanjutan Bisnis"),
        Spacer(0, 3),
    ]
    head = [
        "Lantai",
        "Nama Direktorat",
        "Nama Perusahaan/ Bagian",
        "Jumlah Karyawan",
        "MTD",
        "BCP (Y/T)",
        "Lokasi Kerja Alternatif (Y/N)",
        "Remarks",
    ]
    rows = [
        [
            _p(unit.floor, SMALL),
            _p(unit.directorate, SMALL),
            _p(unit.unit_name, SMALL),
            _p(unit.employee_count, CENTER),
            _p(unit.mtd, CENTER),
            _p(_yes_no(unit.has_bcp), CENTER),
            _p(_yes_no(unit.alternate_site, "Y", "N"), CENTER),
            _p(unit.remarks, SMALL),
        ]
        for unit in data.occupants
    ]
    rows.append([_p("TOTAL", SMALL_BOLD), "", "", _p(total, CENTER_BOLD)] + [""] * 4)
    story.append(_table(head, rows, [40, 120, 200, 50, 60, 50, 70], total_row=True))

    story += [
        PageBreak(),
        KeepTogether(
            [
                _band("Section D: Recovery Team Structure"),
                Spacer(0, 3),
                *_diagram(data, "recovery_team"),
            ]
        ),
    ]
    head = ["Level", "Team", "Role", "Name", "Nomor HP/ Ext", "Nomor Telp. Rumah"]
    rows = []
    previous = None
    for member in data.recovery_team:
        label, level = RECOVERY_TEAM_LABELS.get(member.team, (member.team, ""))
        # A role with several people is written once, above its people (as the workbook).
        same = (member.team, member.role) == previous
        previous = (member.team, member.role)
        rows.append(
            [
                _p(level, CENTER),
                _p(label, SMALL),
                _p(None if same else member.role, SMALL),
                _p(member.name, SMALL),
                _p(member.mobile, SMALL),
                _p(member.home_phone, SMALL),
            ]
        )
    story.append(_table(head, rows, [34, 150, 200, 170, 110]))

    story += [
        Spacer(0, 8),
        CondPageBreak(120),
        KeepTogether([_band("Section E: Call Tree"), Spacer(0, 3), *_diagram(data, "call_tree")]),
    ]
    head = ["Level", "Nama", "Nama yang dapat dihubungi", "Divisi/ Departemen", "HP", "Rumah"]
    rows = []
    previous = None
    for entry in data.call_tree:
        # A caller who calls several contacts is written once, above them (as the workbook).
        same = (entry.level, entry.caller) == previous
        previous = (entry.level, entry.caller)
        rows.append(
            [
                _p(f"Level {entry.level}", CENTER),
                _p(None if same else entry.caller, SMALL),
                _p(entry.contact_name, SMALL),
                _p(entry.division, SMALL),
                _p(entry.mobile, SMALL),
                _p(entry.home_phone, SMALL),
            ]
        )
    story.append(_table(head, rows, [40, 150, 170, 190, 110]))
    story.append(Spacer(0, 2))
    if data.kind == "branch":
        labels = (
            "Level 1 (NRSOH contact to BOSM, Head of Div or BCM Fasilitator)",
            "Level 2 (BOSM, Head of Div dan BCM Fasilitator contact to ERT, DAT, Core, "
            "Head of dept, CMC, impacted IMT)",
            "Level 3 (Pic lvl 2 menghubungi PIC lvl 3)",
        )
    else:
        labels = CALL_TREE_LABELS.values()
    story.append(_p(" · ".join(labels), TINY))
    return story


def _diagram(data: ReportData, name: str) -> list:
    """The chart of RA configuration > Team diagrams, as on the workbook's LCP sheet."""
    picture = data.diagrams.get(name)
    if picture is None:
        return []
    scale = min(WIDTH * 0.7 / picture.width, DIAGRAM_HEIGHT / picture.height)
    image = Image(
        io.BytesIO(picture.data), width=picture.width * scale, height=picture.height * scale
    )
    image.hAlign = "LEFT"
    return [image, Spacer(0, 4)]


def _table(head: list[str], rows: list, widths: list[float], total_row: bool = False) -> Table:
    widths = [*widths, WIDTH - sum(widths)]
    empty = not rows or (total_row and len(rows) == 1)
    if empty:
        rows = [[_p("None recorded.", SMALL)] + [""] * (len(head) - 1), *rows]
    table = Table([[_p(t, HEAD) for t in head], *rows], colWidths=widths, repeatRows=1)
    style = [
        *BASE_STYLE,
        ("BACKGROUND", (0, 0), (-1, 0), BLUE),
        ("VALIGN", (0, 0), (-1, 0), "MIDDLE"),
    ]
    if empty:
        style.append(("SPAN", (0, 1), (-1, 1)))
    if total_row:
        style += [("SPAN", (0, -1), (2, -1)), ("BACKGROUND", (0, -1), (-1, -1), LIGHT)]
    table.setStyle(TableStyle(style))
    return table


# --- Sign-off history ------------------------------------------------------------------------


def _history(data: ReportData) -> list:
    if not data.history:
        return []
    rows = [
        [
            _p(f"{wib(at):%d-%b-%Y %H:%M} WIB", SMALL),
            _p(action, SMALL),
            _p(role, SMALL),
            _p(user, SMALL),
            _p(comment, SMALL),
        ]
        for at, action, role, user, comment in data.history
    ]
    return [
        Spacer(0, 10),
        CondPageBreak(100),
        _band("Sign-off history (BCM Tools)"),
        Spacer(0, 3),
        _table(["When", "Action", "Step", "By", "Comment"], rows, [90, 70, 150, 140]),
    ]
