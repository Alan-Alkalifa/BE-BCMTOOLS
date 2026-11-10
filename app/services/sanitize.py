"""Cleaning text that comes from outside (an imported workbook, an uploaded file's name) and
writing text safely into Excel exports.

Coming in, `clean_text` keeps what a person wrote but drops what they can't see: control
characters, zero-width and bidirectional-override characters, odd line endings and non-breaking
spaces. Going out, `excel_text_cell` makes text that starts like a formula (=, +, -, @, tab,
carriage return) a plain text cell, so an exported value never runs as a formula in Excel
(OWASP: CSV/formula injection).
"""

from __future__ import annotations

import posixpath
import re
import unicodedata

# C0 and C1 control characters except the line feed (tabs become spaces first).
_CONTROL = re.compile("[\x00-\x09\x0b-\x1f\x7f-\x9f]")
# Invisible format characters: zero-width space/joiners, word joiner, BOM, soft hyphen, and the
# bidirectional marks and overrides that can make text read differently from what it holds.
_INVISIBLE = re.compile("[\u00ad\u200b-\u200f\u202a-\u202e\u2060-\u2064\u2066-\u2069\ufeff]")
# Spaces that look like a space: no-break, figure, narrow no-break, ideographic, and the like.
_SPACES = re.compile("[\u00a0\u1680\u2000-\u200a\u202f\u205f\u3000]")
FORMULA_START = ("=", "+", "-", "@", "\t", "\r")


def clean_text(value: str) -> str:
    """The text as written, minus what can't be seen: Unicode NFC, one kind of line break,
    tabs and look-alike spaces as plain spaces, no control or invisible characters, every line
    trimmed, no blank lines at either end. Spacing inside a line is left as written."""
    text = unicodedata.normalize("NFC", value)
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\t", " ")
    text = _SPACES.sub(" ", text)
    text = _INVISIBLE.sub("", text)
    text = _CONTROL.sub("", text)
    lines = [line.strip() for line in text.split("\n")]
    return "\n".join(lines).strip("\n")


def clean_filename(name: str | None, limit: int = 255) -> str | None:
    """An uploaded file's name to show and log: its last path part (no folders), cleaned, on one
    line, at most `limit` characters. None when nothing is left."""
    if not name:
        return None
    base = posixpath.basename(name.replace("\\", "/"))
    text = " ".join(clean_text(base).split())
    return text[:limit] or None


def excel_text_cell(cell) -> None:
    """An openpyxl cell holding text that starts like a formula is written as text, never as a
    formula (openpyxl makes any string starting with = a formula)."""
    value = cell.value
    if isinstance(value, str) and value.startswith(FORMULA_START):
        cell.data_type = "s"


def append_safe(sheet, values: list) -> None:
    """`sheet.append(values)` with every text cell kept as text (see `excel_text_cell`)."""
    sheet.append(values)
    for cell in sheet[sheet.max_row]:
        excel_text_cell(cell)
