"""BCP > Manage: the BCP as PDF (reportlab, decided 8 Dec 2026), in the order of the Word: cover
and Histori dokumen, Proposal for Approval with its sign-off, Bab 1-9 and Lampiran 1-15. Unlike
the Word it prints the standard text of the BCP's configuration version, and it is also given
before the BCP is final, as a preview with a DRAFT mark on every page.
"""

from __future__ import annotations

import io
from collections.abc import Sequence
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.lib.utils import ImageReader
from reportlab.platypus import (
    BaseDocTemplate,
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

from ..admin.mail_layout import LOGO_PATH
from .document import IMAGE_TITLES, BcpDocument, Condition, Site, lines

MIME_TYPE = "application/pdf"
PAGE = A4
MARGIN = 16 * mm
WIDTH = PAGE[0] - 2 * MARGIN
CIMB_RED = colors.HexColor("#790008")
NAVY = colors.HexColor("#1F3864")
LIGHT = colors.HexColor("#F1F5F9")
GRID = colors.HexColor("#CBD5E1")
MUTED = colors.HexColor("#475569")
WFH = "Bekerja dari rumah (Work From Home)"
STATUS_LABELS = {"approved": "Disetujui", "rejected": "Ditolak", "pending": "Menunggu"}
# Helvetica (the PDF's built-in font) has no arrows: the K2 scenarios say A↓B↑.
GLYPHS = str.maketrans({"↓": " down ", "↑": " up ", "≤": "<=", "≥": ">="})

BAB_1 = (
    ("1.1", "Kata pengantar", "kata_pengantar"),
    ("1.2", "Tujuan", "tujuan"),
    ("1.3", "Dasar penyusunan", "dasar_penyusunan"),
    ("1.4", "Ruang lingkup", "ruang_lingkup"),
    ("1.5", "Penggunaan dokumen BC Plan", "penggunaan"),
    ("1.6", "Uji coba", "uji_coba"),
    ("1.7", "Pengkinian", "pengkinian"),
    ("1.8", "Asumsi & batasan-batasan", "asumsi"),
    ("1.9", "Budget/anggaran", "budget"),
)
BAB_2 = (
    ("2.1", "Crisis Management Team (CMT)", "cmt"),
    ("2.2", "Crisis Coordination Team (CCT)", "cct"),
    ("2.3", "Incident Management Team (IMT)", "imt"),
    ("2.4", "Recovery Task Force (RTF)", "rtf"),
    ("2.5", "Keterkaitan dokumen BCM lainnya", "keterkaitan"),
    ("2.6", "Eskalasi krisis", "eskalasi"),
    ("2.7", "Mekanisme eskalasi", "mekanisme_eskalasi"),
)


def _style(name: str, size: float = 9, bold: bool = False, **kw) -> ParagraphStyle:
    return ParagraphStyle(
        name,
        fontName="Helvetica-Bold" if bold else "Helvetica",
        fontSize=size,
        leading=size * 1.3,
        **kw,
    )


TEXT = _style("bcp_doc_text", spaceAfter=3)
CELL = _style("bcp_doc_cell", 8)
CELL_BOLD = _style("bcp_doc_cell_bold", 8, bold=True)
HEAD = _style("bcp_doc_head", 8, bold=True, textColor=colors.white)
BULLET = _style("bcp_doc_bullet", leftIndent=10, bulletIndent=2, spaceAfter=2)
SMALL = _style("bcp_doc_small", 7.5, textColor=MUTED)
H1 = _style("bcp_doc_h1", 13, bold=True, textColor=CIMB_RED, spaceBefore=4, spaceAfter=6)
H2 = _style("bcp_doc_h2", 10.5, bold=True, textColor=NAVY, spaceBefore=6, spaceAfter=3)
COVER_TITLE = _style("bcp_doc_cover", 22, bold=True, textColor=CIMB_RED, alignment=1)
COVER_SUB = _style("bcp_doc_cover_sub", 14, bold=True, textColor=NAVY, alignment=1)
COVER_TEXT = _style("bcp_doc_cover_text", 10, alignment=1)


def _clean(value: object) -> str:
    return escape("" if value is None else str(value).translate(GLYPHS))


def _p(value: object, style: ParagraphStyle = CELL) -> Paragraph:
    text = _clean(value) or "-"
    return Paragraph(text.replace("\n", "<br/>"), style)


def _cell(value: object) -> Paragraph:
    """A table cell: a list prints one line per item."""
    if isinstance(value, list | tuple):
        return _p("\n".join(str(v) for v in value if v))
    return _p(value)


def _text(value: str | None) -> list:
    """Configuration text as paragraphs: lines starting with "- " as bullets."""
    out = []
    for raw in (value or "").splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith(("- ", "• ")):
            out.append(Paragraph(_clean(line[2:].strip()), BULLET, bulletText="•"))
        else:
            out.append(Paragraph(_clean(line), TEXT))
    return out


def _table(
    head: Sequence[str], rows: Sequence[Sequence], widths: Sequence[float], empty: str = "-"
) -> Table:
    body = [[_cell(v) for v in row] for row in rows] or [[_p(empty)] + [_p("") for _ in head[1:]]]
    table = Table(
        [[Paragraph(_clean(h), HEAD) for h in head], *body],
        colWidths=[w * WIDTH for w in widths],
        repeatRows=1,
    )
    style = [
        ("GRID", (0, 0), (-1, -1), 0.5, GRID),
        ("BACKGROUND", (0, 0), (-1, 0), NAVY),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("TOPPADDING", (0, 0), (-1, -1), 3),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
    ]
    if not rows:
        style.append(("SPAN", (0, 1), (-1, 1)))
    table.setStyle(TableStyle(style))
    return table


def _key_values(rows: Sequence[tuple[str, object]]) -> Table:
    table = Table(
        [[_p(k, CELL_BOLD), _cell(v)] for k, v in rows], colWidths=[0.3 * WIDTH, 0.7 * WIDTH]
    )
    table.setStyle(
        TableStyle(
            [
                ("GRID", (0, 0), (-1, -1), 0.5, GRID),
                ("BACKGROUND", (0, 0), (0, -1), LIGHT),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ]
        )
    )
    return table


def _site(site: Site) -> Table:
    if site.work_from_home:
        return _key_values([("Lokasi", WFH)])
    return _key_values(
        [
            ("Nama gedung", site.building),
            ("Lantai / ruang", site.floor_room),
            ("Alamat", site.address),
            ("No telepon / fax", site.phone_line),
        ]
    )


def _picture(doc: BcpDocument, purpose: str) -> list:
    out: list = [Paragraph(_clean(IMAGE_TITLES[purpose]), H2)]
    image = doc.images.get(purpose)
    if not image:
        return [*out, Paragraph("Belum ada gambar.", SMALL)]
    try:
        # Decode it now: a picture that only looks like a PNG or JPEG (images.py checks the
        # signature) would otherwise stop the whole PDF while it is drawn.
        reader = ImageReader(io.BytesIO(image[0]))
        reader.getRGBData()
        width, height = reader.getSize()
    except (OSError, ValueError, SyntaxError):
        return [*out, Paragraph("Gambar tidak dapat dibaca; unggah ulang gambarnya.", SMALL)]
    scale = min(WIDTH / width, 150 * mm / height, 1.0)
    return [*out, Image(io.BytesIO(image[0]), width=width * scale, height=height * scale)]


def _cover(doc: BcpDocument) -> list:
    logo = (
        [Image(str(LOGO_PATH), width=24 * mm, height=24 * mm), Spacer(1, 12 * mm)]
        if LOGO_PATH.exists()
        else []
    )
    return [
        Spacer(1, 30 * mm),
        *logo,
        Paragraph("PROSEDUR", COVER_SUB),
        Spacer(1, 6 * mm),
        Paragraph("BUSINESS CONTINUITY PLAN", COVER_TITLE),
        Spacer(1, 4 * mm),
        Paragraph(_clean(doc.unit), COVER_SUB),
        Spacer(1, 3 * mm),
        Paragraph(_clean(f"{doc.ref_no} · Ver. {doc.version} · {doc.version_date}"), COVER_TEXT),
        Paragraph(
            _clean(" · ".join(x for x in (doc.directorate, doc.sub_directorate) if x)), COVER_TEXT
        ),
        Spacer(1, 14 * mm),
        _table(
            ["Lokasi kerja utama", "Lokasi kerja alternatif"],
            [[_site_lines(doc.main), _site_lines(doc.alt)]],
            [0.5, 0.5],
        ),
        Spacer(1, 6 * mm),
        _table(
            ["Koordinator Business Continuity Management"],
            [[[doc.coordinator or "-", *([doc.main.address] if doc.main.address else [])]]],
            [1.0],
        ),
        PageBreak(),
    ]


def _site_lines(site: Site) -> list[str]:
    if site.work_from_home:
        return [WFH]
    place = ", ".join(x for x in (site.building, site.floor_room) if x)
    return [x for x in (place, site.address, site.phone_line) if x] or ["-"]


def _proposal(doc: BcpDocument) -> list:
    signers = [
        (
            s.title,
            [s.name or "-", s.position] if s.position else [s.name or "-"],
            STATUS_LABELS.get(s.status or "", s.status or "Belum diajukan"),
            s.decided,
        )
        for s in doc.signers
    ]
    return [
        Paragraph("PT. BANK CIMB NIAGA, Tbk · PROPOSAL FOR APPROVAL", H1),
        Paragraph("Private &amp; Confidential", SMALL),
        Paragraph("Objective", H2),
        *_text(doc.objective),
        Paragraph("Reasons for approval required", H2),
        *_text(doc.reasons),
        Paragraph("Background", H2),
        *_text(doc.background),
        Paragraph("Rational", H2),
        *[Paragraph(_clean(line), BULLET, bulletText="•") for line in doc.rational or ["-"]],
        Paragraph("Summary of changes", H2),
        _table(
            ["No", "Ketentuan sebelum", "Ketentuan usulan", "Rationale / regulatory"],
            [(no, lines(b), lines(a), lines(r)) for no, (b, a, r) in enumerate(doc.changes, 1)],
            [0.07, 0.31, 0.31, 0.31],
        ),
        Paragraph("Persetujuan", H2),
        _table(
            ["Tahap", "Nama / jabatan", "Status", "Tanggal"],
            signers,
            [0.34, 0.36, 0.15, 0.15],
        ),
        PageBreak(),
    ]


def _section(number: str, title: str, text: str | None) -> list:
    return [Paragraph(_clean(f"{number}  {title}"), H2), *_text(text)]


def _lod(doc: BcpDocument) -> list:
    levels = doc.lod.get("levels") or []
    criteria = doc.lod.get("criteria") or []
    if not levels or not criteria:
        return []
    share = 0.75 / len(levels)
    return [
        Paragraph("2.8  Tingkat gangguan (Level of Disruption)", H2),
        _table(
            ["Kriteria", *(level["label"] for level in levels)],
            [
                (c["label"], *((c.get("descriptions") or {}).get(lv["code"], "") for lv in levels))
                for c in criteria
            ],
            [0.25, *([share] * len(levels))],
        ),
    ]


def _condition(number: str, cond: Condition) -> list:
    out: list = [Paragraph(_clean(f"{number}  {cond.title}"), H2), *_text(cond.intro)]
    if cond.columns and cond.per_function:
        out.append(
            _table(
                ["Fungsi kritikal", *(c["label"] for c in cond.columns)],
                [
                    (name, *(fields.get(c["code"]) or "" for c in cond.columns))
                    for name, fields, _ in cond.per_function
                ],
                [0.3, *([0.7 / len(cond.columns)] * len(cond.columns))],
            )
        )
        out.append(Spacer(1, 2 * mm))
    out.append(
        _table(
            ["Fungsi bisnis kritikal", "Skenario", "Prosedur", "PIC"],
            [(fn, scenario, steps, pic) for fn, _, scenario, steps, pic in cond.rows],
            [0.2, 0.2, 0.44, 0.16],
        )
    )
    return out


def _chapters(doc: BcpDocument) -> list:
    std = doc.standard
    out: list = [Paragraph("1. PENDAHULUAN", H1)]
    for number, title, key in BAB_1:
        out += _section(number, title, std.get(key))
    out += [
        Paragraph("1.10  Daftar istilah dan definisi", H2),
        _table(["Istilah", "Definisi"], doc.glossary, [0.3, 0.7]),
        PageBreak(),
        Paragraph("2. MANAJEMEN KRISIS (CRISIS MANAGEMENT)", H1),
    ]
    for number, title, key in BAB_2:
        out += _section(number, title, std.get(key))
    out += [*_lod(doc), PageBreak(), Paragraph("3. LOKASI", H1)]
    out += [Paragraph("3.1  Lokasi kerja utama", H2), _site(doc.main)]
    out += [Paragraph("3.2  Lokasi kerja alternatif", H2), _site(doc.alt)]
    out += _section("3.3", "Assembly area", std.get("lokasi_assembly"))
    out += _section("3.4", "Crisis Command Centre (CCC)", std.get("ccc"))
    out += [PageBreak(), Paragraph("4. FUNGSI BISNIS DAN SISTEM APLIKASI", H1)]
    for i, (title, definition, rows) in enumerate(doc.chapters, 1):
        out += [Paragraph(_clean(f"4.{i}  {title}"), H2), *_text(definition)]
        out.append(
            _table(
                ["No", "Fungsi bisnis", "Sistem aplikasi", "MTD", "RTO"],
                rows,
                [0.07, 0.35, 0.34, 0.12, 0.12],
            )
        )
    out += [
        PageBreak(),
        Paragraph("5. PROSES PEMULIHAN", H1),
        Paragraph("5.1  Prioritas pemulihan", H2),
        _table(
            ["Prioritas", "Urutan pemulihan", "Fungsi bisnis kritikal", "Unit kerja"],
            doc.recovery,
            [0.12, 0.16, 0.42, 0.3],
        ),
        *_section("5.2", "Prosedur pemulihan", std.get("prosedur_pemulihan")),
        Paragraph("5.3  Kebutuhan pemulihan", H2),
        Paragraph("Lihat Lampiran 11 Kebutuhan di lokasi kerja alternatif.", TEXT),
        PageBreak(),
        Paragraph("6. PROSEDUR WORKAROUND", H1),
    ]
    for i, cond in enumerate(doc.conditions, 1):
        out += _condition(f"6.{i}", cond)
    out += [
        PageBreak(),
        Paragraph("7. KEMBALI KE KONDISI NORMAL", H1),
        *_text(std.get("kembali_normal")),
    ]
    out += [Paragraph("8. UJI COBA DOKUMEN BC PLAN", H1), *_text(std.get("uji_coba_dokumen"))]
    out += [Paragraph("9. PENGKINIAN DOKUMEN BC PLAN", H1), *_text(std.get("pengkinian_dokumen"))]
    return [*out, PageBreak()]


def _lampiran(doc: BcpDocument) -> list:
    team = ["Nama", "Jabatan struktural", "Jabatan krisis", "HP", "Kantor"]
    team_w = [0.24, 0.26, 0.2, 0.15, 0.15]
    staff = ["Nama", "Jabatan", "HP", "Kantor"]
    staff_w = [0.3, 0.34, 0.18, 0.18]
    director, cct = doc.director or {}, doc.cct_head or {}

    def lead(key: str) -> str:
        name, phone = doc.leads.get(key, ("", ""))
        return f"{name} – {phone}" if name and phone else name or "-"

    def numbered(rows: list) -> list:
        return [(f"{no}.", *row) for no, row in enumerate(rows, 1)]

    def part(number: int, title: str) -> list:
        return [Paragraph(_clean(f"LAMPIRAN {number}  {title}"), H1)]

    return [
        *part(1, "Incident Management Team (IMT)"),
        _table(team, doc.imt, team_w),
        *part(2, "Recovery Task Force (RTF)"),
        _table(team, doc.rtf, team_w),
        *part(3, "Daftar staff di lokasi kerja alternatif"),
        _table(staff, doc.staff_alt, staff_w),
        *part(4, "Daftar staff di lokasi kerja utama"),
        _table(staff, doc.staff_main, staff_w),
        *part(5, "Eskalasi"),
        _key_values(
            [
                (
                    "Director unit (CMT)",
                    " – ".join(x for x in (director.get("name"), director.get("position")) if x)
                    or "-",
                ),
                (
                    "CCT Head unit",
                    " – ".join(x for x in (cct.get("name"), cct.get("phone")) if x) or "-",
                ),
                ("Ketua IMT", lead("imt_lead")),
                ("Ketua IMT alternatif", lead("imt_alternate")),
                ("Ketua RTF", lead("rtf_lead")),
                ("Ketua RTF alternatif", lead("rtf_alternate")),
            ]
        ),
        PageBreak(),
        *part(6, "Ketergantungan kepada pihak internal"),
        _table(["Nama", "Divisi / departemen", "HP", "Kantor"], doc.internal, staff_w),
        *part(7, "Ketergantungan kepada pihak eksternal"),
        _table(
            ["Perusahaan", "Layanan", "Nama", "Kantor", "HP", "Fax"],
            doc.external,
            [0.2, 0.2, 0.18, 0.14, 0.14, 0.14],
        ),
        PageBreak(),
        *part(8, "Peta lokasi"),
        *_picture(doc, "alt_site_map"),
        *_picture(doc, "main_site_map"),
        PageBreak(),
        *part(9, "Tata letak ruang - lokasi kerja alternatif"),
        *_picture(doc, "alt_layout"),
        *_text(doc.notes.get("layout")),
        PageBreak(),
        *part(10, "Lokasi assembly area"),
        *_picture(doc, "assembly_main"),
        *_text(doc.notes.get("assembly_main")),
        *_picture(doc, "assembly_alt"),
        *_text(doc.notes.get("assembly_alt")),
        PageBreak(),
        *part(11, "Kebutuhan di lokasi kerja alternatif"),
        _table(
            ["No", "Item", "Keterangan", "Jumlah"],
            [(no, item, lines(note), qty) for no, item, note, qty in numbered(doc.needs)],
            [0.07, 0.28, 0.5, 0.15],
        ),
        *part(12, "Checklist kesiapan di lokasi kerja"),
        _table(
            ["No", "Item", "Status", "Keterangan"], numbered(doc.checklist), [0.07, 0.43, 0.2, 0.3]
        ),
        *part(13, "Nomor kontak darurat"),
        _table(
            ["No", "Nama pelayanan umum", "No. telepon", "No. fax"],
            numbered(doc.emergency),
            [0.07, 0.53, 0.22, 0.18],
        ),
        *part(14, "Daftar jumlah minimum dan kapasitas karyawan"),
        _table(
            ["No", "Fungsi kritikal", "Jumlah minimal", "Keahlian yang dibutuhkan", "Keterangan"],
            numbered(doc.min_staff),
            [0.07, 0.3, 0.13, 0.3, 0.2],
        ),
        PageBreak(),
        *part(15, "Workflow prosedur workaround"),
        *_picture(doc, "workaround_flow"),
    ]


def render(doc: BcpDocument) -> bytes:
    buf = io.BytesIO()
    title = f"BUSINESS CONTINUITY PLAN {doc.unit}"
    version = f"Versi/Tanggal: {doc.version}/{doc.version_date}"

    def on_page(canvas, template) -> None:
        canvas.saveState()
        if canvas.getPageNumber() > 1:
            canvas.setFont("Helvetica-Bold", 7.5)
            canvas.setFillColor(NAVY)
            canvas.drawString(MARGIN, PAGE[1] - 10 * mm, title.translate(GLYPHS)[:110])
            canvas.setFont("Helvetica", 7.5)
            canvas.drawRightString(PAGE[0] - MARGIN, PAGE[1] - 10 * mm, version)
            canvas.setStrokeColor(CIMB_RED)
            canvas.line(MARGIN, PAGE[1] - 11.5 * mm, PAGE[0] - MARGIN, PAGE[1] - 11.5 * mm)
        canvas.setFont("Helvetica", 7.5)
        canvas.setFillColor(MUTED)
        canvas.drawString(MARGIN, 9 * mm, "Confidential to Bank CIMB Niaga Tbk")
        canvas.drawRightString(PAGE[0] - MARGIN, 9 * mm, str(canvas.getPageNumber()))
        if not doc.final:
            # A preview: the signed document is the Word of the final BCP.
            canvas.setFont("Helvetica-Bold", 90)
            canvas.setFillColor(colors.Color(0.79, 0.0, 0.03, alpha=0.12))
            canvas.translate(PAGE[0] / 2, PAGE[1] / 2)
            canvas.rotate(45)
            canvas.drawCentredString(0, -30, "DRAFT")
        canvas.restoreState()

    pdf = BaseDocTemplate(
        buf,
        pagesize=PAGE,
        leftMargin=MARGIN,
        rightMargin=MARGIN,
        topMargin=MARGIN,
        bottomMargin=MARGIN,
        title=title,
        author="BCM Tools",
    )
    frame = Frame(MARGIN, MARGIN, WIDTH, PAGE[1] - 2 * MARGIN, id="body")
    pdf.addPageTemplates([PageTemplate(id="bcp", frames=[frame], onPage=on_page)])
    history = _table(
        ["No", "Versi", "Tanggal", "Bagian yang direvisi", "Revisi oleh"],
        [(f"{no}.", *row) for no, row in enumerate(doc.history, 1)],
        [0.07, 0.1, 0.15, 0.48, 0.2],
    )
    story = [
        *_cover(doc),
        KeepTogether([Paragraph("HISTORI DOKUMEN", H1), history]),
        PageBreak(),
        *_proposal(doc),
        *_chapters(doc),
        *_lampiran(doc),
    ]
    pdf.build(story)
    return buf.getvalue()
