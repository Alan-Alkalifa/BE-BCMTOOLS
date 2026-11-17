"""PDF report laid out like the printed SCCA Tools V4.2 workbook.

Pages follow the workbook's print order: SCC_Rating, A3 Interdependency, SCC_Result
(scores, charts, criticality matrix, recovery values and the eight sign-off boxes).
"""

from __future__ import annotations

import io
from datetime import UTC, datetime
from xml.sax.saxutils import escape

from reportlab.graphics.charts.barcharts import HorizontalBarChart
from reportlab.graphics.shapes import Circle, Drawing, Line, Rect, String
from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER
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

from ....models import SccaAssessment
from .context import (
    DIMENSION_NAMES,
    DIMENSION_TITLES,
    FORM_VERSION,
    RATING_NAMES,
    ReportData,
    build_report_data,
    format_date,
    format_percent,
    hours_text,
    level_text,
    percent_text,
)

MIME_TYPE = "application/pdf"
PAGE = landscape(A4)
MARGIN = 10 * mm
WIDTH = PAGE[0] - 2 * MARGIN

NAVY = colors.HexColor("#1F3864")
BAND = colors.HexColor("#4472C4")
HEAD = colors.HexColor("#D9E1F2")
LIGHT = colors.HexColor("#F2F2F2")
NO_GUIDE = colors.HexColor("#D9D9D9")
PICKED = colors.HexColor("#FFF2CC")
GRID = colors.HexColor("#8EA9DB")
DARK_RED = colors.HexColor("#C00000")
CATEGORY_COLOURS = {
    "Critical": colors.HexColor("#FF0000"),
    "Very Important": colors.HexColor("#FFC000"),
    "Important": colors.HexColor("#FFFF00"),
    "Necessary": colors.HexColor("#D8E4BC"),
    "Other": colors.HexColor("#00B050"),
}
CATEGORY_TEXT = {"Critical": colors.white}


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
GUIDE = _style("guide", 5.2)
BOLD = _style("bold", bold=True)
SMALL_BOLD = _style("small_bold", 5.6, bold=True)
HEAD_TEXT = _style("head", 6.5, bold=True, alignment=TA_CENTER)
TINY_HEAD = _style("tiny_head", 5.4, bold=True, alignment=TA_CENTER)
BAND_TEXT = _style("band", 8, bold=True, textColor=colors.white)
TITLE = _style("title", 11, bold=True, textColor=NAVY)
LABEL = _style("label", 7.5, bold=True)
VALUE = _style("value", 7.5)
CENTER = _style("center", 6.5, alignment=TA_CENTER)
CENTER_BOLD = _style("center_bold", 7, bold=True, alignment=TA_CENTER)


def _p(text: object, style: ParagraphStyle = TEXT) -> Paragraph:
    content = escape("" if text is None else str(text)).replace("\n", "<br/>")
    return Paragraph(content, style)


def build_pdf(assessment: SccaAssessment) -> bytes:
    return render_pdf(build_report_data(assessment))


def render_pdf(data: ReportData) -> bytes:
    buffer = io.BytesIO()
    generated = datetime.now(UTC).strftime("%d %b %Y %H:%M UTC")
    doc = _Document(buffer, data, generated)
    story = [
        *_rating_section(data),
        PageBreak(),
        *_interdependency_section(data),
        PageBreak(),
        *_result_section(data),
        *_gap_section(data),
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
    def __init__(self, buffer, data: ReportData, generated: str):
        super().__init__(
            buffer,
            pagesize=PAGE,
            leftMargin=MARGIN,
            rightMargin=MARGIN,
            topMargin=MARGIN + 4,
            bottomMargin=MARGIN + 4,
            title=f"SCCA - {data.application_name}",
            author="BCM Tools",
            subject="System Criticality Categorisation Assessment",
        )
        self.data = data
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
        left = f"{self.data.ref_no or 'SCCA draft'} · {self.data.application_name}"
        canvas.drawString(MARGIN, MARGIN - 2, f"{left} · Generated {self.generated}")
        canvas.drawRightString(PAGE[0] - MARGIN, MARGIN - 2, f"Proprietary of BCM · {FORM_VERSION}")
        canvas.restoreState()


# --- SCC_Rating ------------------------------------------------------------------------------


def _rating_section(data: ReportData) -> list:
    header_rows = [
        (
            "Nama Aplikasi",
            f"{data.application_name} ({data.application_code})"
            if data.application_code
            else data.application_name,
        ),
        ("Deskripsi Aplikasi", data.application_description),
        ("Tanggal Assessment", format_date(data.assessment_date)),
        ("Application Owner (Business Unit)", data.application_owner),
        ("IT Support", data.it_support),
        ("Business Stakeholders", data.business_stakeholders),
        ("Pelaksana Assessment", data.assessor),
        ("Contributor (IT Support)", data.contributor or data.it_support),
    ]
    header = Table(
        [[_p(label, LABEL), _p(":", LABEL), _p(value, VALUE)] for label, value in header_rows],
        colWidths=[130, 8, WIDTH - 138],
    )
    header.setStyle(
        TableStyle(
            [
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("BACKGROUND", (2, 0), (2, -1), colors.HexColor("#FFFFE0")),
                ("LEFTPADDING", (0, 0), (-1, -1), 2),
                ("RIGHTPADDING", (0, 0), (-1, -1), 2),
                ("TOPPADDING", (0, 0), (-1, -1), 1),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 1),
            ]
        )
    )
    meta = _p(
        f"SCCA ref. {data.ref_no or '—'} · Formula {data.formula_version} · "
        f"Reason: {data.assessment_reason or '—'} · Next review due: "
        f"{format_date(data.due_date) or '—'}",
        SMALL,
    )
    story: list = [header, Spacer(0, 3), meta, Spacer(0, 6)]
    for dimension in ("C", "I", "A", "P"):
        story.append(CondPageBreak(120))
        story.append(_rating_table(data, dimension))
        story.append(Spacer(0, 8))
    story.append(
        _p(
            "*Critical Business Function (CBF) adalah Fungsi yang dianggap kritikal bagi Bank "
            "berdasarkan proses BIA (Business Impact Analysis).",
            SMALL,
        )
    )
    return story


def _rating_table(data: ReportData, dimension: str) -> Table:
    widths = [58, 14, 120, 44, 116]
    guide_width = (WIDTH - sum(widths)) / 5
    widths += [guide_width] * 5
    head = ["Component", "", f"Guided Questions for {DIMENSION_NAMES[dimension]}"]
    head += ["Rating", "Justification"]
    head += [f"{RATING_NAMES[level]} ({level})" for level in (5, 4, 3, 2, 1)]
    rows = [
        [_p(DIMENSION_TITLES[dimension], BAND_TEXT)] + [""] * 9,
        [_p(text, HEAD_TEXT) for text in head],
    ]
    style = [
        ("SPAN", (0, 0), (-1, 0)),
        ("BACKGROUND", (0, 0), (-1, 0), BAND),
        ("BACKGROUND", (0, 1), (-1, 1), HEAD),
        ("GRID", (0, 1), (-1, -1), 0.4, GRID),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 2),
        ("RIGHTPADDING", (0, 0), (-1, -1), 2),
        ("TOPPADDING", (0, 0), (-1, -1), 1.5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 1.5),
    ]
    for index, question in enumerate(data.questions_for(dimension), start=2):
        row = [
            _p(question.component, SMALL_BOLD),
            _p(question.code, SMALL_BOLD),
            _p(question.question, SMALL),
            _p(question.rating_label, CENTER_BOLD if question.rating else CENTER),
            _p(question.justification, SMALL),
        ]
        for column, level in enumerate((5, 4, 3, 2, 1), start=5):
            if level in question.guides:
                row.append(_p(question.guides[level], GUIDE))
                if question.rating == level:
                    style.append(("BACKGROUND", (column, index), (column, index), PICKED))
                    style.append(("BOX", (column, index), (column, index), 1, NAVY))
            else:
                row.append("")
                style.append(("BACKGROUND", (column, index), (column, index), NO_GUIDE))
        rows.append(row)
        style.append(("BACKGROUND", (3, index), (3, index), LIGHT))
    table = Table(rows, colWidths=widths, repeatRows=2, splitByRow=True)
    table.setStyle(TableStyle(style))
    return table


# --- A3 Interdependency ----------------------------------------------------------------------


def _interdependency_section(data: ReportData) -> list:
    notes = (
        "1) Full: Tidak memiliki workaround/ solusi alternatif jika sistem upstream atau "
        "downstream sedang down.<br/>2) Partial: Terdapat workaround manual.<br/>"
        "3) No: Tanpa Ketergantungan, sistem dapat melanjutkan proses dengan data terakhir "
        "yang berhasil diinput."
    )
    story = [
        Paragraph(f"Nama Aplikasi : {escape(data.application_name)}", TITLE),
        Spacer(0, 3),
        _p(
            "A3 - Keterkaitan Aplikasi (Interdependency) - Aplikasi atau Layanan Kritikal yang "
            "bergantung pada ketersediaan dan Output dari aplikasi ini.",
            BOLD,
        ),
        Spacer(0, 2),
        Paragraph(notes, SMALL),
        Spacer(0, 6),
    ]
    widths = [22, 100, 52, 64, 58, 38, 40, 44, 52, 52, 140]
    widths.append(WIDTH - sum(widths))
    head = [
        "No.",
        "Application Name",
        "Application Code",
        "SCCA Ref",
        "System Criticality Category",
        "RTO (hours)",
        "RPO",
        "DR Capacity (%)",
        "Online or Batch (state time)",
        "Dependency (Full/Partial/No)",
        "If Partial (P), to state the process workaround",
        "To state Gaps from Group Recovery Architecture Standard, if any.",
    ]
    rows = [[_p(text, HEAD_TEXT) for text in head]]
    style = [
        ("BACKGROUND", (0, 0), (-1, 0), HEAD),
        ("GRID", (0, 0), (-1, -1), 0.4, GRID),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 2),
        ("RIGHTPADDING", (0, 0), (-1, -1), 2),
    ]
    blocks = (
        (
            "Upstream Applications/Services (Aplikasi lain yang memicu terjadinya aktivitas "
            "bisnis atau proses pada Aplikasi tersebut)",
            data.upstream,
        ),
        (
            "Downstream Applications/Services (Aplikasi lain yang menerima/ memproses hasil "
            "kerja atau instruksi dari Aplikasi tersebut)",
            data.downstream,
        ),
    )
    for title, items in blocks:
        index = len(rows)
        rows.append([_p(title, BOLD)] + [""] * 11)
        style += [("SPAN", (0, index), (-1, index)), ("BACKGROUND", (0, index), (-1, index), LIGHT)]
        if not items:
            rows.append([_p("—", CENTER)] + [_p("No systems recorded.", SMALL)] + [""] * 10)
            style.append(("SPAN", (1, len(rows) - 1), (-1, len(rows) - 1)))
        for number, item in enumerate(items, start=1):
            rows.append(
                [
                    _p(number, CENTER),
                    _p(item["name"]),
                    _p(item["code"] or "—"),
                    _p(_scca_ref(item)),
                    _p(item["criticality_category"]),
                    _p(hours_text(item["rto"])),
                    _p(item["rpo"]),
                    _p(percent_text(item["dr_capacity"], 0)),
                    _p(item["processing_mode"]),
                    _p(item["dependency"]),
                    _p(item["workaround"], SMALL),
                    _p(item["gaps"], SMALL),
                ]
            )
    table = Table(rows, colWidths=widths, repeatRows=1, splitByRow=True)
    table.setStyle(TableStyle(style))
    story.append(table)
    return story


# --- SCC_Result ------------------------------------------------------------------------------


def _scca_ref(item: dict) -> str:
    if not item["scca_ref"]:
        return "—"
    when = f"\nFinal {item['scca_final_date']}" if item["scca_final_date"] else ""
    return f"{item['scca_ref']}{when}"


def _gap_section(data: ReportData) -> list:
    """The gap summary of Manage (never reviewer or approver notes)."""
    lines = data.gaps or ["No gaps."]
    return [
        CondPageBreak(80),
        Spacer(0, 8),
        _p("Gaps to explain", TITLE),
        Spacer(0, 3),
        *[_p(f"• {line}", TEXT) for line in lines],
    ]


def _result_section(data: ReportData) -> list:
    charts = Table(
        [[_dimension_chart(data, dimension) for dimension in ("C", "I", "A", "P")]],
        colWidths=[WIDTH / 4] * 4,
    )
    charts.setStyle(TableStyle([("ALIGN", (0, 0), (-1, -1), "CENTER")]))

    left_width = WIDTH * 0.6
    right_width = WIDTH - left_width - 8
    left = [
        _result_table(data, left_width),
        Spacer(0, 6),
        _matrix(data, left_width),
    ]
    right = _recovery_tables(data, right_width)
    body = Table([[left, right]], colWidths=[left_width + 8, right_width])
    body.setStyle(
        TableStyle(
            [
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("LEFTPADDING", (0, 0), (-1, -1), 0),
                ("RIGHTPADDING", (0, 0), (0, 0), 8),
            ]
        )
    )
    return [charts, Spacer(0, 4), body, Spacer(0, 6), KeepTogether(_signoff_table(data))]


def _dimension_chart(data: ReportData, dimension: str) -> Drawing:
    questions = data.questions_for(dimension)
    width, height = WIDTH / 4 - 6, 92
    drawing = Drawing(width, height)
    drawing.add(
        String(
            width / 2,
            height - 9,
            DIMENSION_TITLES[dimension],
            fontName="Helvetica-Bold",
            fontSize=7,
            textAnchor="middle",
            fillColor=NAVY,
        )
    )
    chart = HorizontalBarChart()
    chart.x, chart.y = 92, 22
    chart.width, chart.height = width - 100, height - 38
    # Bottom-to-top like Excel's bar chart: the last question on top.
    chart.data = [[q.rating or 0 for q in questions]]
    chart.categoryAxis.categoryNames = [_short(q.component, 30) for q in questions]
    chart.categoryAxis.labels.fontSize = 4.8
    chart.categoryAxis.labels.fontName = "Helvetica"
    chart.categoryAxis.labels.boxAnchor = "e"
    chart.valueAxis.valueMin = 0
    chart.valueAxis.valueMax = 5
    chart.valueAxis.valueStep = 1
    chart.valueAxis.labels.fontSize = 5
    chart.valueAxis.labels.fontName = "Helvetica"
    chart.bars[0].fillColor = BAND
    chart.bars[0].strokeColor = None
    chart.barWidth = 6
    drawing.add(chart)
    score = data.scores.get(dimension)
    drawing.add(
        String(
            width / 2,
            3,
            f"{DIMENSION_NAMES[dimension]}: {format_percent(score, 1)}",
            fontName="Helvetica-Bold",
            fontSize=6.5,
            textAnchor="middle",
        )
    )
    return drawing


def _text(x: float, y: float, text: str, size: float = 5.5, bold: bool = False, **kw) -> String:
    return String(
        x,
        y,
        text,
        fontName="Helvetica-Bold" if bold else "Helvetica",
        fontSize=size,
        **kw,
    )


def _short(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _tick(checked: bool) -> str:
    return "[X]" if checked else "[  ]"


def _result_table(data: ReportData, width: float) -> Table:
    category = data.computed_category or "—"
    upgrade = data.override_type == "upgrade"
    downgrade = data.override_type == "downgrade"
    rows = [
        [
            _p("Dimension", HEAD_TEXT),
            "",
            _p("Rating %", HEAD_TEXT),
            _p("Rating Level", HEAD_TEXT),
            _p("Upgrade/Downgrade", HEAD_TEXT),
            _p("Justification/Process Workaround/Remarks:", HEAD_TEXT),
        ],
        [
            _p("CIA Characteristics", BOLD),
            "",
            _p(format_percent(data.cia_score), CENTER_BOLD),
            _p(level_text(data.cia_level, "CIA"), CENTER_BOLD),
            _p(f"{_tick(upgrade)} Upgrade", TEXT),
            _p(data.justification, SMALL),
        ],
        [
            _p("Potential Loss Impact", BOLD),
            "",
            _p(format_percent(data.poloss_score), CENTER_BOLD),
            _p(level_text(data.poloss_level, "POLOSS"), CENTER_BOLD),
            _p(f"{_tick(downgrade)} Downgrade", TEXT),
            "",
        ],
        [
            _p("System Criticality Category (SCC)", BOLD),
            "",
            "",
            _p(category, CENTER_BOLD),
            _p(
                "Input New SCC: "
                + (data.override_category if data.override_type and data.override_category else ""),
                TEXT,
            ),
            "",
        ],
        [
            _p(data.application_name, BOLD),
            "",
            "",
            "",
            _p("CIM/MKK/RA Ref No:", BOLD),
            _p(data.cim_ref_no, TEXT),
        ],
    ]
    widths = [90, 20, 48, 54, 78]
    widths.append(width - sum(widths))
    table = Table(rows, colWidths=widths)
    colour = CATEGORY_COLOURS.get(category, colors.white)
    style = [
        ("GRID", (0, 0), (-1, -1), 0.4, GRID),
        ("BACKGROUND", (0, 0), (-1, 0), HEAD),
        ("SPAN", (0, 0), (1, 0)),
        ("SPAN", (0, 1), (1, 1)),
        ("SPAN", (0, 2), (1, 2)),
        ("SPAN", (0, 3), (2, 3)),
        ("SPAN", (0, 4), (3, 4)),
        ("SPAN", (5, 1), (5, 3)),
        ("BACKGROUND", (3, 3), (3, 3), colour),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("VALIGN", (5, 1), (5, 3), "TOP"),
    ]
    if data.final_category and data.final_category != data.computed_category:
        style.append(("BACKGROUND", (4, 3), (4, 3), PICKED))
    table.setStyle(TableStyle(style))
    return table


def _matrix(data: ReportData, width: float) -> Drawing:
    height = 150
    drawing = Drawing(width, height)
    left, bottom = 62, 40
    grid_w, grid_h = width - left - 10, height - bottom - 18
    cell_w, cell_h = grid_w / 5, grid_h / 5
    drawing.add(
        String(
            left + grid_w / 2,
            height - 10,
            "System Criticality Categorisation",
            fontName="Helvetica-Bold",
            fontSize=8,
            textAnchor="middle",
            fillColor=NAVY,
        )
    )
    poloss_bands = {5: "81 - 100 %", 4: "61 - 80 %", 3: "41 - 60 %", 2: "21 - 40 %", 1: "0 - 20 %"}
    for cia in range(1, 6):
        for poloss in range(1, 6):
            category = data.matrix.get((cia, poloss), "")
            x = left + (cia - 1) * cell_w
            y = bottom + (poloss - 1) * cell_h
            drawing.add(
                Rect(
                    x,
                    y,
                    cell_w,
                    cell_h,
                    fillColor=CATEGORY_COLOURS.get(category, colors.white),
                    strokeColor=colors.white,
                    strokeWidth=1,
                )
            )
            drawing.add(
                String(
                    x + cell_w / 2,
                    y + cell_h / 2 - 2,
                    category,
                    fontName="Helvetica",
                    fontSize=5.5,
                    textAnchor="middle",
                    fillColor=CATEGORY_TEXT.get(category, colors.black),
                )
            )
    for poloss in range(1, 6):
        y = bottom + (poloss - 1) * cell_h + cell_h / 2
        drawing.add(_text(left - 4, y + 1, f"{poloss}-PoLoss", 5.5, textAnchor="end"))
        drawing.add(_text(left - 4, y - 6, f"( {poloss_bands[poloss]} )", 4.5, textAnchor="end"))
    for cia in range(1, 6):
        x = left + (cia - 1) * cell_w + cell_w / 2
        drawing.add(_text(x, bottom - 8, f"{cia}-CIA", 5.5, textAnchor="middle"))
        drawing.add(_text(x, bottom - 14, f"( {poloss_bands[cia]} )", 4.5, textAnchor="middle"))
    drawing.add(
        String(
            left + grid_w / 2,
            bottom - 24,
            "CIA Characteristic Level ( Rating )",
            fontName="Helvetica-Bold",
            fontSize=6,
            textAnchor="middle",
        )
    )
    drawing.add(
        String(
            8,
            bottom + grid_h + 4,
            "Potential Loss Impact Level (Rating)",
            fontName="Helvetica-Bold",
            fontSize=5.5,
        )
    )
    drawing.add(Line(left, bottom, left + grid_w, bottom, strokeColor=colors.black))
    drawing.add(Line(left, bottom, left, bottom + grid_h, strokeColor=colors.black))
    if data.cia_score is not None and data.poloss_score is not None:
        x = left + min(max(data.cia_score, 0), 1) * grid_w
        y = bottom + min(max(data.poloss_score, 0), 1) * grid_h
        drawing.add(Circle(x, y, 5, fillColor=NAVY, strokeColor=colors.white, strokeWidth=1.2))
        drawing.add(
            String(
                x + 7,
                y + 3,
                f"{format_percent(data.cia_score)}, {format_percent(data.poloss_score)}",
                fontName="Helvetica-Bold",
                fontSize=5.5,
            )
        )
    legend_x = left
    for category, colour in CATEGORY_COLOURS.items():
        drawing.add(
            Rect(legend_x, 2, 46, 9, fillColor=colour, strokeColor=colors.grey, strokeWidth=0.3)
        )
        drawing.add(
            _text(
                legend_x + 23,
                4.5,
                category,
                5,
                textAnchor="middle",
                fillColor=CATEGORY_TEXT.get(category, colors.black),
            )
        )
        legend_x += 50
    return drawing


def _block(title: str, labels: list[str], values: list[str], width: float, fill) -> Table:
    columns = len(labels)
    dark = fill in (NAVY, DARK_RED)
    rows = [
        [_p(title, BAND_TEXT if dark else BOLD)] + [""] * (columns - 1),
        [_p(text, TINY_HEAD) for text in labels],
        [_p(text or "", CENTER) for text in values],
    ]
    table = Table(rows, colWidths=[width / columns] * columns)
    table.setStyle(
        TableStyle(
            [
                ("SPAN", (0, 0), (-1, 0)),
                ("BACKGROUND", (0, 0), (-1, 0), fill),
                ("BACKGROUND", (0, 1), (-1, 1), HEAD),
                ("GRID", (0, 0), (-1, -1), 0.4, GRID),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("LEFTPADDING", (0, 0), (-1, -1), 2),
                ("RIGHTPADDING", (0, 0), (-1, -1), 2),
                ("TOPPADDING", (0, 0), (-1, -1), 1),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 1.5),
            ]
        )
    )
    return table


def _recovery_tables(data: ReportData, width: float) -> list:
    rec = data.recovery

    def get(kind: str, field: str) -> str:
        value = rec.get(kind, {}).get(field)
        if not value:
            return ""
        if field == "availability_sla":
            return percent_text(value, 2)
        if field in {"rto", "mtd"}:
            return hours_text(value)
        if field == "dr_capacity" and kind != "final":
            return percent_text(value, 0)
        return value

    blocks = [
        _block(
            "Current IT Committed Values",
            [
                "Availability/SLA",
                "RTO (hours)",
                "RPO",
                "HA (Prod/DR)",
                "DR Capacity (%)",
                "Instance",
            ],
            [
                get("current_it", "availability_sla"),
                get("current_it", "rto"),
                get("current_it", "rpo"),
                get("current_it", "ha"),
                get("current_it", "dr_capacity"),
                get("current_it", "instance_type"),
            ],
            width,
            NAVY,
        ),
        _block(
            "Business Requirements",
            [
                "Availability/SLA",
                "MTD (hours)",
                "RTO (hours)",
                "RPO",
                "DR Capacity (%)",
                "Customer Facing",
            ],
            [
                get("business", "availability_sla"),
                get("business", "mtd"),
                get("business", "rto"),
                get("business", "rpo"),
                get("business", "dr_capacity"),
                data.customer_facing,
            ],
            width,
            NAVY,
        ),
        _block(
            "Application Details",
            ["Country", "Vendor Name", "Deployment Model", "Business Day", "Business Hours (WIB)"],
            [
                data.country,
                data.vendor_name,
                data.deployment_model,
                data.business_days,
                data.business_hours,
            ],
            width,
            HEAD,
        ),
        _block(
            "Regulatory Requirements",
            ["MTD (hours)", "RTO (hours)", "RPO"],
            [get("regulatory", "mtd"), get("regulatory", "rto"), get("regulatory", "rpo")],
            width,
            DARK_RED,
        ),
        _block(
            "Final System Characteristics",
            [
                "Availability/SLA",
                "MTD (hours)",
                "RTO (hours)",
                "RPO",
                "HA (Prod/DR)",
                "DR Capacity (%)",
            ],
            [
                get("final", "availability_sla"),
                get("final", "mtd"),
                get("final", "rto"),
                get("final", "rpo"),
                get("final", "ha"),
                get("final", "dr_capacity"),
            ],
            width,
            NAVY,
        ),
        _block(
            "CIMBN Recovery Architecture Standard",
            [
                "Availability/SLA (per year)",
                "RTO (hours)",
                "RPO",
                "HA (Prod/DR)",
                "DR Capacity (%)",
                "DR Type",
            ],
            [
                get("cimbn_standard", "availability_sla"),
                get("cimbn_standard", "rto"),
                get("cimbn_standard", "rpo"),
                get("cimbn_standard", "ha"),
                get("cimbn_standard", "dr_capacity"),
                get("cimbn_standard", "dr_type"),
            ],
            width,
            colors.HexColor("#C6E0B4"),
        ),
    ]
    flow: list = []
    for block in blocks:
        flow += [block, Spacer(0, 3)]
    flow += _dr_block(data, width)
    return flow


def _dr_block(data: ReportData, width: float) -> list:
    """The DR decision under the recovery tables: outcome, answers, the suggested DR (Lampiran
    10) and the information of the category (Lampiran 8)."""
    dr = data.dr
    if not dr:
        return []
    first = 0.38 * width
    grid = [
        ("GRID", (0, 0), (-1, -1), 0.4, GRID),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 2),
        ("RIGHTPADDING", (0, 0), (-1, -1), 2),
        ("TOPPADDING", (0, 0), (-1, -1), 1),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 1.5),
    ]
    title = "DR Decision" + (f" · {dr['category']}" if dr["category"] else "")
    rows: list = [[_p(title, BAND_TEXT), ""]]
    style = [("SPAN", (0, 0), (-1, 0)), ("BACKGROUND", (0, 0), (-1, 0), NAVY)]
    if dr["note"]:
        rows.append([_p(dr["note"], SMALL), ""])
        style.append(("SPAN", (0, len(rows) - 1), (-1, len(rows) - 1)))
    if dr["mtd"]:
        rows.append([_p("MTD (Lampiran 8)", TINY_HEAD), _p(dr["mtd"])])
    if dr["outcome"]:
        rows.append([_p("Outcome", TINY_HEAD), Paragraph(f"<b>{escape(dr['outcome'])}</b>", TEXT)])
        rows.append([_p("Reason", TINY_HEAD), _p(dr["reason"], SMALL)])
    for label, value in dr["answers"]:
        rows.append([_p(label, TINY_HEAD), _p(value, SMALL)])
    if dr["suggested"]:
        index = len(rows)
        rows.append([_p(dr["suggested_title"], BOLD), ""])
        style += [("SPAN", (0, index), (-1, index)), ("BACKGROUND", (0, index), (-1, index), LIGHT)]
        rows += [[_p(label, TINY_HEAD), _p(value, SMALL)] for label, value in dr["suggested"]]
    if dr["info"]:
        index = len(rows)
        rows.append([_p("Information (Lampiran 8)", BOLD), ""])
        style += [("SPAN", (0, index), (-1, index)), ("BACKGROUND", (0, index), (-1, index), LIGHT)]
        rows += [[_p(label, TINY_HEAD), _p(value, SMALL)] for label, value in dr["info"]]
    table = Table(rows, colWidths=[first, width - first])
    table.setStyle(TableStyle(grid + style))
    return [table, Spacer(0, 2), _p(dr["footnote"], SMALL)]


def _signoff_table(data: ReportData) -> Table:
    """The steps in approval order, 5 boxes a row (V4.2: the reviewers with the BCM reviewer on
    the first row, the approvers on the second)."""
    title_style = _style(
        "signoff_title", 6.5, bold=True, textColor=colors.white, alignment=TA_CENTER
    )
    columns = 5
    rows: list = []
    style = [
        ("VALIGN", (0, 0), (-1, -1), "BOTTOM"),
        ("TOPPADDING", (0, 0), (-1, -1), 2),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
    ]
    groups = [data.signoffs[i : i + columns] for i in range(0, len(data.signoffs), columns)]
    for group in groups:
        title_row = len(rows)
        titles = [_p(s.title, title_style) for s in group]
        boxes = []
        for s in group:
            lines = [
                escape(f"Name: {s.name}"),
                escape(f"Designation: {s.designation}"),
                escape(f"Sub Dir/ Dir: {s.sub_dir}"),
            ]
            stamp = f'<font color="#2E7D32"><b>{escape(s.stamp)}</b></font><br/>' if s.stamp else ""
            boxes.append(Paragraph(stamp + "<br/>".join(lines), TEXT))
        padding = columns - len(group)
        rows.append(titles + [""] * padding)
        rows.append(boxes + [""] * padding)
        last = len(group) - 1
        style.append(("GRID", (0, title_row), (last, title_row + 1), 0.5, colors.black))
        style.append(("BACKGROUND", (0, title_row), (last, title_row), colors.black))
        style.append(("VALIGN", (0, title_row), (-1, title_row), "MIDDLE"))
    table = Table(rows, colWidths=[WIDTH / columns] * columns, rowHeights=[None, 46] * len(groups))
    table.setStyle(TableStyle(style))
    return table
