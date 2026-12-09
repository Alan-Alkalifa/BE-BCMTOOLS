"""BCP > Manage: the BCP as Word. The bank's own Template BCP Unit Kerja ver.23
(`templates/bcp_template_ver23.docx`, a copy of docs/excel) is filled at XML level, so the cover,
headers, styles, numbering and table of contents are the template's (decided 8 Dec 2026: no new
library). Only a final BCP gets a Word (`document.WORD_STATUSES`).

Where the unit's data goes is fixed by the template's body (its top-level paragraphs and tables,
counted from 0). Each place is checked against the template's own text first (`_at`), so a new
template version fails the tests instead of printing data in the wrong place.

What stays as the template prints it (prototype): the bank's standard text of Bab 1, 2, 7, 8 and 9
(with the unit's name filled in; the PDF prints the configuration's text), the Level of Disruption
tables, the call tree drawing of Lampiran 5 apart from the names, and the blank Incident Log of
Lampiran 16, which is filled in during an incident.
"""

from __future__ import annotations

from pathlib import Path

from .document import IMAGE_TITLES, UNIT_PLACEHOLDERS, BcpDocument, Signer, Site, lines
from .docx_package import Docx, W, text_of

TEMPLATE = Path(__file__).parent / "templates" / "bcp_template_ver23.docx"
WFH = "Bekerja dari rumah (Work From Home)"
NO_IMAGE = "Belum ada gambar."

# Sign-off tables of the Proposal for Approval: (body index, signer cells as (row, column), and
# whether name, position and dates sit in rows 1-3 of a column rather than in one cell).
SIGNOFF_TABLES = {
    "prepared": (28, [(1, 1), (1, 2)], False),
    "reviewed": (30, [(1, 1), (1, 2)], True),
    "rcu": (32, [(1, 1)], True),
    "mandatory": (35, [(2, 1), (2, 2), (3, 1), (3, 2)], False),
    "approval": (40, [(2, 1)], False),
}
# The template's workaround scenarios of Kondisi 2 (its three procedure columns).
K2_SCENARIOS = ("k2_bankwide_a_b_down", "k2_bankwide_a_down_b_up", "k2_local")
K5_ENDPOINT = "k5_endpoint"


def _at(elements: list, index: int, expected: str):
    """Body element `index`, after checking it still says `expected`."""
    element = elements[index]
    if expected.casefold() not in text_of(element).casefold():
        raise LookupError(f"Template element {index} no longer says {expected!r}")
    return element


def _rows(table) -> list:
    return table.findall(f"{W}tr")


def _cell(table, row: int, column: int):
    return _rows(table)[row].findall(f"{W}tc")[column]


def _numbered(rows: list[tuple]) -> list[tuple]:
    return [(f"{no}.", *row) for no, row in enumerate(rows, 1)]


def _phone_lines(site: Site) -> list[str]:
    out = []
    if site.phone or site.ext:
        tel = f"Telp. {site.phone}".strip() if site.phone else "Telp. -"
        out.append(tel + (f", ext. {site.ext}" if site.ext else ""))
    if site.fax:
        out.append(f"Fax. {site.fax}")
    return out


def _cover_site(site: Site) -> list[str]:
    if site.work_from_home:
        return [WFH]
    place = ", ".join(part for part in (site.building, site.floor_room) if part)
    return [line for line in (place, site.address, *_phone_lines(site)) if line] or ["-"]


def _month_year(doc: BcpDocument) -> str:
    """The cover's "Nov.2024": month and year of the version date ("08 Des 2026")."""
    parts = doc.version_date.split()
    return f"{parts[1]}.{parts[2]}" if len(parts) == 3 else doc.version_date


def _signer_lines(signer: Signer, group: str) -> tuple[str, str, list[str]]:
    signed = signer.decided if signer.status == "approved" else ""
    dates = (
        [f"Date: {signed}"]
        if group in ("prepared", "approval")
        else ["Received Date: ", f"Signed Date: {signed}"]
    )
    return signer.name or "-", signer.position, dates


def _fill_signoff(d: Docx, els: list, doc: BcpDocument) -> None:
    for group, (index, slots, split) in SIGNOFF_TABLES.items():
        table = els[index]
        people = [s for s in doc.signers if s.group == group]
        for slot, (row, column) in enumerate(slots):
            mine = people[slot : slot + 1] if slot < len(slots) - 1 else people[slot:]
            if not mine:
                for offset in range(3 if split else 1):
                    if row + offset < len(_rows(table)):
                        d.set_cell(_cell(table, row + offset, column), "")
                continue
            if split:
                name, position, dates = _signer_lines(mine[0], group)
                d.set_cell(_cell(table, row, column), name)
                d.set_cell(_cell(table, row + 1, column), position)
                d.set_cell(_cell(table, row + 2, column), dates)
                continue
            stacked: list[str] = []
            for signer in mine:
                name, position, dates = _signer_lines(signer, group)
                stacked += [name, position, *dates]
            d.set_cell(_cell(table, row, column), [line for line in stacked if line])


def _fill_site(d: Docx, table, site: Site) -> None:
    values = (
        [WFH, "-", "-", "-"]
        if site.work_from_home
        else [site.building, site.floor_room, site.address, site.phone_line]
    )
    for row, value in zip(_rows(table), values, strict=False):
        d.set_cell(row.findall(f"{W}tc")[-1], value or "-")


def _fill_workarounds(d: Docx, els: list, doc: BcpDocument) -> None:
    by_code = {cond.code: cond for cond in doc.conditions}

    k1 = by_code.get("k1_main_site")
    d.fill_rows(
        els[438],
        1,
        [(fn, "", [scenario, *steps], pic) for fn, _, scenario, steps, pic in k1.rows]
        if k1
        else [],
    )

    k2 = by_code.get("k2_system_network")
    k2_rows = []
    if k2:
        columns = [c["code"] for c in k2.columns][:2]
        for i, label in enumerate(c["label"] for c in k2.columns[:2]):
            d.set_cell(_cell(els[447], 0, 2 + i), label)
        for no, (name, fields, by_scenario) in enumerate(k2.per_function, 1):
            systems = [fields.get(code) or "" for code in columns]
            systems += [""] * (2 - len(systems))
            k2_rows.append(
                (str(no), name, *systems, *(by_scenario.get(code, []) for code in K2_SCENARIOS))
            )
    d.fill_rows(els[447], 1, k2_rows)

    for code, index in (("k3_staff_shortage", 453), ("k4_pandemic", 458)):
        cond = by_code.get(code)
        table = els[index]
        if cond and cond.intro:
            d.set_cell(_cell(table, 1, 0), lines(cond.intro) or "")
        rows = cond.rows if cond else []
        if code == "k3_staff_shortage":
            d.fill_rows(table, 2, [(fn, steps, pic) for fn, _, _, steps, pic in rows])
        else:
            d.fill_rows(table, 2, [(fn, "", steps, pic) for fn, _, _, steps, pic in rows])

    k5 = by_code.get("k5_cyber")
    rows = k5.rows if k5 else []
    d.fill_rows(
        els[513], 1, [(steps, pic) for _, code, _, steps, pic in rows if code == K5_ENDPOINT]
    )
    d.fill_rows(
        els[524], 1, [(fn, steps, pic) for fn, code, _, steps, pic in rows if code != K5_ENDPOINT]
    )


def _fill_escalation(d: Docx, els: list, doc: BcpDocument) -> None:
    """The names in the call tree drawing of Lampiran 5 (text boxes)."""

    def person(key: str) -> str:
        name, phone = doc.leads.get(key, ("", ""))
        return f"{name or '-'} – {phone or 'no. hp'}"

    director = doc.director or {}
    cct = doc.cct_head or {}
    texts = (
        (
            "Director Unit:",
            f"Director Unit: {director.get('name') or '-'}"
            + (f" ({director['position']})" if director.get("position") else ""),
        ),
        (
            "CCT Head Unit:",
            f"CCT Head Unit: {cct.get('name') or '-'} – {cct.get('phone') or 'no. hp'}",
        ),
        ("Ketua IMT Alt", f"Ketua IMT Alternatif: {person('imt_alternate')}"),
        ("Ketua IMT:", f"Ketua IMT: {person('imt_lead')}"),
        ("Ketua RTF Alt", f"Ketua RTF Alternatif: {person('rtf_alternate')}"),
        ("Ketua RTF:", f"Ketua RTF: {person('rtf_lead')}"),
    )
    for element in els[600:627]:
        for paragraph in element.iter(f"{W}p"):
            if paragraph is element:
                continue
            current = text_of(paragraph).strip()
            for prefix, text in texts:
                if current.startswith(prefix):
                    d.set_paragraph(paragraph, text)
                    break


def _picture_block(d: Docx, model, purpose: str, doc: BcpDocument, note: str = "") -> list:
    block = [d.paragraph_like(model, IMAGE_TITLES[purpose])]
    image = doc.images.get(purpose)
    block.append(d.picture(*image) if image else d.paragraph_like(model, NO_IMAGE))
    if note:
        block.append(d.paragraph_like(model, "Catatan:"))
        block += [d.paragraph_like(model, line) for line in lines(note)]
    return block


def render(doc: BcpDocument) -> bytes:
    d = Docx(TEMPLATE.read_bytes())
    els = d.children()

    # Cover and Histori dokumen.
    cover = _at(els, 5, "BUSINESS CONTINUITY PLAN")
    d.replace("Ver. 01", f"Ver. {doc.version}", list(cover.iter(f"{W}p")))
    d.replace("Nov.2024", _month_year(doc), list(cover.iter(f"{W}p")))
    sites = _at(els, 8, "LOKASI KERJA UTAMA")
    d.set_cell(_cell(sites, 1, 0), _cover_site(doc.main))
    d.set_cell(_cell(sites, 1, 1), _cover_site(doc.alt))
    coordinator = _at(els, 11, "KOORDINATOR")
    d.set_cell(
        _cell(coordinator, 1, 0),
        [doc.coordinator or "-"]
        + ([f"Lantai/Ruang: {doc.main.floor_room}"] if doc.main.floor_room else [])
        + ([doc.main.address] if doc.main.address else [])
        + _phone_lines(doc.main),
    )
    _at(els, 16, "HISTORI DOKUMEN")
    d.fill_rows(
        els[18],
        1,
        [
            (no, version, day, lines(sections), by)
            for no, version, day, sections, by in _numbered(doc.history)
        ],
    )

    # Proposal for Approval.
    d.set_paragraph(_at(els, 46, "Permohonan persetujuan"), " ".join(lines(doc.objective)))
    d.set_paragraph(_at(els, 49, "Kebijakan Manual Framework"), " ".join(lines(doc.reasons)))
    d.set_paragraph(_at(els, 52, "Periode kaji ulang"), " ".join(lines(doc.background)))
    _at(els, 54, "RATIONAL")
    d.replace_block(els[55:60], [d.paragraph_like(els[55], line) for line in doc.rational or ["-"]])
    d.remove(_at(els, 65, "DIBAWAH INI ADALAH CONTOH"))
    d.fill_rows(
        els[66],
        1,
        [
            (no, lines(before), lines(after), lines(why))
            for no, before, after, why in _numbered(doc.changes)
        ],
    )
    _at(els, 28, "Disiapkan oleh")
    _at(els, 40, "Approval by")
    _fill_signoff(d, els, doc)

    # Bab 3 Lokasi, Bab 4 Fungsi bisnis, Bab 5 Prioritas pemulihan.
    _at(els, 366, "Lokasi Kerja Utama")
    _fill_site(d, els[368], doc.main)
    _at(els, 370, "Lokasi Kerja Alternatif")
    _fill_site(d, els[372], doc.alt)
    for index, chapter in zip((393, 399, 404), doc.chapters, strict=False):
        _at(els, index, "Sistem Aplikasi")
        d.fill_rows(els[index], 1, [(f"{no}.", *rest) for no, *rest in chapter[2]])
    _at(els, 416, "Urutan Pemulihan")
    d.fill_rows(els[416], 1, doc.recovery)

    # Bab 6 Prosedur workaround.
    _at(els, 436, "KONDISI 1")
    _at(els, 443, "KONDISI 2")
    _at(els, 451, "KONDISI 3")
    _at(els, 457, "KONDISI 4")
    _at(els, 493, "KONDISI 5")
    _fill_workarounds(d, els, doc)
    d.remove(_at(els, 523, "Untuk BCP unit lainnya"))

    # Lampiran 1-7: crisis teams, staff, escalation, contacts.
    _at(els, 564, "LAMPIRAN 1")
    d.fill_rows(els[567], 2, doc.imt)
    _at(els, 571, "LAMPIRAN 2")
    d.fill_rows(els[574], 2, doc.rtf)
    _at(els, 578, "LAMPIRAN 3")
    d.fill_rows(els[582], 2, doc.staff_alt)
    _at(els, 586, "LAMPIRAN 4")
    d.fill_rows(els[591], 2, doc.staff_main)
    _at(els, 596, "LAMPIRAN 5")
    _fill_escalation(d, els, doc)
    _at(els, 635, "LAMPIRAN 6")
    d.fill_rows(els[638], 2, doc.internal)
    _at(els, 642, "LAMPIRAN 7")
    d.fill_rows(els[645], 2, doc.external)

    # Lampiran 8-10 and 15: the BCP's pictures in place of the template's examples.
    _at(els, 649, "LAMPIRAN 8")
    plain = els[651]
    d.replace_block(
        els[651:659],
        _picture_block(d, plain, "alt_site_map", doc)
        + _picture_block(d, plain, "main_site_map", doc),
    )
    _at(els, 660, "LAMPIRAN 9")
    d.replace_block(els[662:697], _picture_block(d, plain, "alt_layout", doc, doc.notes["layout"]))
    _at(els, 698, "LAMPIRAN 10")
    d.replace_block(
        els[700:712], _picture_block(d, plain, "assembly_main", doc, doc.notes["assembly_main"])
    )
    d.replace_block(
        els[713:728], _picture_block(d, plain, "assembly_alt", doc, doc.notes["assembly_alt"])
    )

    # Lampiran 11-14: needs, checklist, emergency numbers, minimum staff.
    _at(els, 729, "LAMPIRAN 11")
    d.remove(_at(els, 732, "CONTOH"))
    d.fill_rows(
        els[733], 1, [(no, item, lines(note), qty) for no, item, note, qty in _numbered(doc.needs)]
    )
    _at(els, 738, "LAMPIRAN 12")
    d.fill_rows(els[744], 1, _numbered(doc.checklist))
    _at(els, 748, "LAMPIRAN 13")
    d.fill_rows(els[751], 1, _numbered(doc.emergency))
    d.set_paragraph(_at(els, 754, "Disesuaikan"), "")
    _at(els, 755, "LAMPIRAN 14")
    d.set_paragraph(_at(els, 758, "Unit kerja / Cabang"), f"Unit kerja / Cabang:  {doc.unit}")
    d.set_paragraph(_at(els, 759, "Tanggal Diisi"), f"Tanggal Diisi:  {doc.version_date}")
    d.fill_rows(els[761], 1, _numbered(doc.min_staff))
    _at(els, 770, "LAMPIRAN 15")
    d.replace_block(els[772:782], _picture_block(d, plain, "workaround_flow", doc))
    _at(els, 782, "LAMPIRAN 16")

    # The unit's name, version and date everywhere the template asks for them.
    for placeholder in UNIT_PLACEHOLDERS:
        d.replace(placeholder, doc.unit)
    header_pairs = [(placeholder, doc.unit) for placeholder in UNIT_PLACEHOLDERS] + [
        ("NON RETAIL CREDIT ADMINISTRATION (NRCA)", doc.unit),
        ("1.0/dd-mmm-yyyy", f"{doc.version}/{doc.version_date}"),
        ("1.0/dd-mm-yyyy", f"{doc.version}/{doc.version_date}"),
        ("5.0/JUN.2023", f"{doc.version}/{doc.version_date}"),
    ]
    for part in d.header_parts():
        d.replace_in_part(part, header_pairs)

    d.drop_comments()
    d.update_fields_on_open()
    d.set_core(f"Business Continuity Plan {doc.unit} {doc.ref_no}")
    return d.save()
