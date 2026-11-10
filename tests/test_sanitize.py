"""Cleaning outside text (imported workbooks, uploaded file names) and safe Excel text cells."""

import io

import openpyxl
import pytest

from app.services.sanitize import append_safe, clean_filename, clean_text


@pytest.mark.parametrize(
    ("raw", "clean"),
    [
        # What a person wrote stays, notes included.
        ("Sesuai dokumen BCP masing-masing", "Sesuai dokumen BCP masing-masing"),
        ("(Sesuai Shift)", "(Sesuai Shift)"),
        ("+62 813-1226-2739", "+62 813-1226-2739"),
        # Invisible characters go: zero-width space and joiner, BOM, soft hyphen.
        ("\ufeffGri\u200bya\u200d CIMB Nia\u00adga 2", "Griya CIMB Niaga 2"),
        # Bidirectional overrides (text that reads differently from what it holds) go.
        ("Legiran\u202e\u2066 (LIC)\u2069\u202c", "Legiran (LIC)"),
        # Control characters go; a tab or a look-alike space becomes a plain space.
        ("Bp.\x07 Legiran\x00\tHP:\u00a00813", "Bp. Legiran HP: 0813"),
        # One kind of line break, lines trimmed, no blank lines at either end.
        (
            "\r\n  Legiran \r\n Emergency Response Team (ERT)\r  \n",
            "Legiran\nEmergency Response Team (ERT)",
        ),
        # Unicode is normalised (a decomposed é becomes one character).
        ("Cafe\u0301", "Caf\u00e9"),
    ],
)
def test_clean_text_keeps_what_was_written_and_drops_what_cant_be_seen(raw, clean):
    assert clean_text(raw) == clean


@pytest.mark.parametrize(
    ("raw", "clean"),
    [
        ("Griya.xlsx", "Griya.xlsx"),
        ("C:\\Users\\ligat\\Desktop\\Griya Niaga 2.xlsx", "Griya Niaga 2.xlsx"),
        ("../../etc/passwd", "passwd"),
        ("Gri\u200bya\nNiaga\x00.xlsx", "Griya Niaga.xlsx"),
        ("", None),
        (None, None),
    ],
)
def test_clean_filename_keeps_only_the_name(raw, clean):
    assert clean_filename(raw) == clean


def test_clean_filename_is_capped():
    assert len(clean_filename("a" * 400 + ".xlsx")) == 255


def test_text_that_starts_like_a_formula_is_exported_as_text():
    """OWASP formula (CSV) injection: openpyxl makes any string starting with = a formula, so
    an exported building name could run in Excel. append_safe keeps it text."""
    book = openpyxl.Workbook()
    sheet = book.active
    values = ['=HYPERLINK("http://evil.example","Klik")', "+62 813", "-", "@SUM(A1)", "Griya", 7]
    append_safe(sheet, values)
    buffer = io.BytesIO()
    book.save(buffer)
    read = openpyxl.load_workbook(io.BytesIO(buffer.getvalue())).active
    cells = list(read[1])
    assert [cell.value for cell in cells] == values
    assert [cell.data_type for cell in cells] == ["s", "s", "s", "s", "s", "n"]
