"""Edit a .docx package at the XML level with lxml: find paragraphs and tables in the body, set
cell text, repeat a table row for data, replace a block of paragraphs, add pictures, and drop
review comments. The BCP Word is the bank's own template (Template BCP Unit Kerja ver.23) filled
in this way, so its styles, numbering, headers, cover and table of contents stay as they are;
`app/services/reports/xlsx_editor.py` does the same for the Excel templates.

Only templates shipped with the application are read here (never an upload).
"""

from __future__ import annotations

import copy
import io
import re
import struct
import zipfile
from collections.abc import Iterable, Sequence

from lxml import etree

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
CT_NS = "http://schemas.openxmlformats.org/package/2006/content-types"
WP_NS = "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"
A_NS = "http://schemas.openxmlformats.org/drawingml/2006/main"
PIC_NS = "http://schemas.openxmlformats.org/drawingml/2006/picture"
W = f"{{{W_NS}}}"
IMAGE_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/image"
COMMENT_PARTS = (
    "word/comments.xml",
    "word/commentsExtended.xml",
    "word/commentsIds.xml",
    "word/commentsExtensible.xml",
    "word/people.xml",
)
EMU_PER_CM = 360000
Cell = str | Sequence[str]


def text_of(element) -> str:
    return "".join(t.text or "" for t in element.iter(f"{W}t"))


def image_size(data: bytes) -> tuple[int, int]:
    """Width and height in pixels of a PNG or JPEG (the BCP image types); (1, 1) if unknown."""
    if data[:8] == b"\x89PNG\r\n\x1a\n" and len(data) >= 24:
        width, height = struct.unpack(">II", data[16:24])
        return max(width, 1), max(height, 1)
    if data[:3] == b"\xff\xd8\xff":
        i = 2
        while i + 9 < len(data):
            if data[i] != 0xFF:
                i += 1
                continue
            marker = data[i + 1]
            length = struct.unpack(">H", data[i + 2 : i + 4])[0]
            if marker in (0xC0, 0xC1, 0xC2) and i + 9 <= len(data):
                height, width = struct.unpack(">HH", data[i + 5 : i + 9])
                return max(width, 1), max(height, 1)
            i += 2 + length
    return 1, 1


class Docx:
    """One .docx in memory: its parts, and `word/document.xml` parsed."""

    def __init__(self, data: bytes) -> None:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            self.parts = {name: archive.read(name) for name in archive.namelist()}
        self.doc = etree.fromstring(self.parts["word/document.xml"])
        self.rels = etree.fromstring(self.parts["word/_rels/document.xml.rels"])
        self.types = etree.fromstring(self.parts["[Content_Types].xml"])
        self.body = self.doc.find(f"{W}body")
        self._pictures = 0

    # --- Finding --------------------------------------------------------------------------

    def children(self) -> list:
        return list(self.body)

    def find(self, contains: str, start: int = 0, style: str | None = None) -> int:
        """The index of the first body paragraph at or after `start` whose text contains
        `contains` (and has `style`, when given). Raises LookupError when there is none, so a
        changed template fails loudly in the tests instead of printing a wrong document."""
        needle = contains.casefold()
        for index, element in enumerate(self.children()[start:], start):
            if element.tag != f"{W}p" or needle not in text_of(element).casefold():
                continue
            if style is None or self.style(element) == style:
                return index
        raise LookupError(f"No paragraph with {contains!r} in the template")

    def table_after(self, index: int, nth: int = 0) -> etree._Element:
        """The `nth` table after body element `index`."""
        seen = 0
        for element in self.children()[index + 1 :]:
            if element.tag == f"{W}tbl":
                if seen == nth:
                    return element
                seen += 1
        raise LookupError("No table there in the template")

    @staticmethod
    def style(paragraph) -> str:
        found = paragraph.find(f"{W}pPr/{W}pStyle")
        return found.get(f"{W}val") if found is not None else ""

    # --- Text -----------------------------------------------------------------------------

    @staticmethod
    def set_paragraph(paragraph, text: str) -> None:
        """Put `text` in the paragraph, in the format of its first run; drawings, fields and
        the other runs go. The paragraph's own properties (style, numbering) stay."""
        runs = paragraph.findall(f"{W}r")
        model = runs[0] if runs else None
        for child in list(paragraph):
            if child.tag != f"{W}pPr":
                paragraph.remove(child)
        run = etree.SubElement(paragraph, f"{W}r")
        if model is not None and model.find(f"{W}rPr") is not None:
            run.append(copy.deepcopy(model.find(f"{W}rPr")))
        node = etree.SubElement(run, f"{W}t")
        node.text = text
        node.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")

    def replace(self, old: str, new: str, elements: Iterable | None = None) -> int:
        """Replace `old` with `new` in every paragraph (also across runs); returns how many
        paragraphs changed. Where `old` spans runs, the paragraph keeps its first run's format."""
        count = 0
        for paragraph in elements if elements is not None else self.body.iter(f"{W}p"):
            # Only this paragraph's own text: one holding a drawing also holds the text box's
            # paragraphs, which are visited on their own.
            texts = [
                t for t in paragraph.iter(f"{W}t") if next(t.iterancestors(f"{W}p")) is paragraph
            ]
            if not texts:
                continue
            if any(old in (t.text or "") for t in texts):
                for t in texts:
                    if t.text and old in t.text:
                        t.text = t.text.replace(old, new)
                count += 1
                continue
            whole = "".join(t.text or "" for t in texts)
            if old in whole:
                texts[0].text = whole.replace(old, new)
                texts[0].set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
                for t in texts[1:]:
                    t.text = ""
                count += 1
        return count

    def set_cell(self, cell, value: Cell) -> None:
        """Fill a table cell with one paragraph per line. The first line takes the format of the
        cell's first paragraph and the others that of its second, as the template writes a
        procedure: a heading line ("Status: SIAGA III") and then its bullets."""
        values = [value] if isinstance(value, str) else list(value) or [""]
        paragraphs = cell.findall(f"{W}p")
        first = paragraphs[0] if paragraphs else etree.SubElement(cell, f"{W}p")
        rest = copy.deepcopy(paragraphs[1] if len(paragraphs) > 1 else first)
        for extra in paragraphs[1:]:
            cell.remove(extra)
        for extra in cell.findall(f"{W}tbl"):
            cell.remove(extra)
        self.set_paragraph(first, values[0])
        last = first
        for line in values[1:]:
            paragraph = copy.deepcopy(rest)
            self.set_paragraph(paragraph, line)
            last.addnext(paragraph)
            last = paragraph

    @staticmethod
    def cells(row) -> list:
        return row.findall(f"{W}tc")

    def fill_rows(
        self, table, head: int, rows: Sequence[Sequence[Cell]], model: int | None = None
    ) -> None:
        """Keep the first `head` rows of `table`, then one copy of the row `model` (default: the
        first row after the head) per data row; the template's example rows go. With no data a
        single empty row stays, so the printed table keeps its shape."""
        all_rows = table.findall(f"{W}tr")
        template = all_rows[model if model is not None else head]
        for row in all_rows[head:]:
            table.remove(row)
        for values in rows or [[""] * len(self.cells(template))]:
            row = copy.deepcopy(template)
            cells = self.cells(row)
            for cell, value in zip(cells, values, strict=False):
                self.set_cell(cell, value)
            for cell in cells[len(values) :]:
                self.set_cell(cell, "")
            table.append(row)

    def replace_in_part(self, part: str, pairs: Sequence[tuple[str, str]]) -> None:
        """`replace` in another XML part (a header or footer)."""
        root = etree.fromstring(self.parts[part])
        changed = 0
        for old, new in pairs:
            changed += self.replace(old, new, list(root.iter(f"{W}p")))
        if changed:
            self.parts[part] = etree.tostring(
                root, xml_declaration=True, encoding="UTF-8", standalone=True
            )

    def header_parts(self) -> list[str]:
        return sorted(
            name for name in self.parts if re.fullmatch(r"word/(header|footer)\d+\.xml", name)
        )

    # --- Blocks ---------------------------------------------------------------------------

    def paragraph_like(self, model, text: str):
        paragraph = copy.deepcopy(model)
        for sect in paragraph.findall(f"{W}pPr/{W}sectPr"):
            sect.getparent().remove(sect)
        self.set_paragraph(paragraph, text)
        return paragraph

    def replace_block(self, doomed: Sequence, new: Sequence) -> None:
        """Put `new` where the body elements `doomed` were. A paragraph that ends a section (it
        holds the section's page setup, headers and footers) is kept, emptied, and bookmarks
        stay so their other end still matches."""
        anchor = doomed[0]
        for element in new:
            anchor.addprevious(element)
        for element in doomed:
            if element.tag == f"{W}p" and element.find(f"{W}pPr/{W}sectPr") is not None:
                for child in list(element):
                    if child.tag != f"{W}pPr":
                        element.remove(child)
            elif element.tag in (f"{W}p", f"{W}tbl"):
                self.body.remove(element)

    def remove(self, element) -> None:
        element.getparent().remove(element)

    # --- Pictures -------------------------------------------------------------------------

    def picture(self, data: bytes, content_type: str, max_cm: float = 16.0, max_h_cm: float = 20.0):
        """A paragraph holding the picture, scaled to fit `max_cm` wide and `max_h_cm` high."""
        self._pictures += 1
        extension = "png" if content_type == "image/png" else "jpeg"
        name = f"word/media/bcp_{self._pictures}.{extension}"
        self.parts[name] = data
        if self.types.find(f"{{{CT_NS}}}Default[@Extension='{extension}']") is None:
            etree.SubElement(
                self.types, f"{{{CT_NS}}}Default", Extension=extension, ContentType=content_type
            )
        rel_id = f"rIdBcp{self._pictures}"
        etree.SubElement(
            self.rels,
            f"{{{REL_NS}}}Relationship",
            Id=rel_id,
            Type=IMAGE_REL,
            Target=name.removeprefix("word/"),
        )
        width, height = image_size(data)
        scale = min(max_cm * EMU_PER_CM / width, max_h_cm * EMU_PER_CM / height)
        cx, cy = int(width * scale), int(height * scale)
        pid = 9000 + self._pictures
        xml = f"""<w:p xmlns:w="{W_NS}" xmlns:r="{R_NS}" xmlns:wp="{WP_NS}" xmlns:a="{A_NS}"
 xmlns:pic="{PIC_NS}"><w:pPr><w:jc w:val="center"/></w:pPr><w:r><w:drawing>
<wp:inline distT="0" distB="0" distL="0" distR="0"><wp:extent cx="{cx}" cy="{cy}"/>
<wp:docPr id="{pid}" name="BCP picture {self._pictures}"/>
<a:graphic><a:graphicData uri="{PIC_NS}"><pic:pic>
<pic:nvPicPr><pic:cNvPr id="{pid}" name="bcp_{self._pictures}.{extension}"/>
<pic:cNvPicPr/></pic:nvPicPr>
<pic:blipFill><a:blip r:embed="{rel_id}"/><a:stretch><a:fillRect/></a:stretch></pic:blipFill>
<pic:spPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="{cx}" cy="{cy}"/></a:xfrm>
<a:prstGeom prst="rect"><a:avLst/></a:prstGeom></pic:spPr></pic:pic></a:graphicData></a:graphic>
</wp:inline></w:drawing></w:r></w:p>"""
        return etree.fromstring(re.sub(r">\s+<", "><", xml))

    # --- Package --------------------------------------------------------------------------

    def drop_comments(self) -> None:
        """Review comments of the template's authors don't travel with a BCP."""
        for tag in ("commentRangeStart", "commentRangeEnd"):
            for node in list(self.doc.iter(f"{W}{tag}")):
                node.getparent().remove(node)
        for node in list(self.doc.iter(f"{W}commentReference")):
            run = node.getparent()
            run.getparent().remove(run)
        for part in COMMENT_PARTS:
            self.parts.pop(part, None)
            override = self.types.find(f"{{{CT_NS}}}Override[@PartName='/{part}']")
            if override is not None:
                self.types.remove(override)
        for rel in list(self.rels):
            if "comments" in rel.get("Type", "") or rel.get("Type", "").endswith("/people"):
                self.rels.remove(rel)

    def update_fields_on_open(self) -> None:
        """Ask Word to refresh the table of contents' page numbers when the file is opened."""
        settings = etree.fromstring(self.parts["word/settings.xml"])
        if settings.find(f"{W}updateFields") is None:
            node = etree.Element(f"{W}updateFields")
            node.set(f"{W}val", "true")
            settings.insert(0, node)
        self.parts["word/settings.xml"] = etree.tostring(
            settings, xml_declaration=True, encoding="UTF-8", standalone=True
        )

    def set_core(self, title: str) -> None:
        """The file's properties: no template author or editor, the BCP's title."""
        core = self.parts.get("docProps/core.xml")
        if core is None:
            return
        root = etree.fromstring(core)
        for node in root:
            local = etree.QName(node).localname
            if local in ("creator", "lastModifiedBy"):
                node.text = "BCM Tools"
            elif local == "title":
                node.text = title
        self.parts["docProps/core.xml"] = etree.tostring(
            root, xml_declaration=True, encoding="UTF-8", standalone=True
        )

    def save(self) -> bytes:
        self.parts["word/document.xml"] = etree.tostring(
            self.doc, xml_declaration=True, encoding="UTF-8", standalone=True
        )
        self.parts["word/_rels/document.xml.rels"] = etree.tostring(
            self.rels, xml_declaration=True, encoding="UTF-8", standalone=True
        )
        self.parts["[Content_Types].xml"] = etree.tostring(
            self.types, xml_declaration=True, encoding="UTF-8", standalone=True
        )
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
            # [Content_Types].xml first, as Office writes it.
            for name in sorted(self.parts, key=lambda n: n != "[Content_Types].xml"):
                archive.writestr(name, self.parts[name])
        return out.getvalue()
