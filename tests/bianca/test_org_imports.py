"""Organization structure: HR and LDAP unit lists, their preview and confirmation."""

from datetime import date

import pytest
from werkzeug.exceptions import Conflict

from app.errors import ValidationFailed
from app.extensions import db
from app.models import OrganizationImport, OrganizationImportUnit
from app.services.bianca import org_changes, org_imports, organization
from tests.conftest import ALAN, make_user


def test_an_import_keeps_its_file_and_units(app):
    imp = OrganizationImport(
        source="hr",
        file_name="units.xlsx",
        file=b"\x00original bytes\xff",
        effective_date=date(2026, 12, 1),
        reference="SK-DIR/2026/030",
    )
    imp.units = [
        OrganizationImportUnit(line=3, directorate="Bank", sub_directorate="Ops", org_group="Net"),
        OrganizationImportUnit(line=2, directorate="Bank", code="BNK"),
    ]
    db.session.add(imp)
    db.session.commit()
    db.session.expire_all()

    saved = db.session.get(OrganizationImport, imp.id)
    assert saved.file == b"\x00original bytes\xff"
    assert saved.status == "preview"
    assert [unit.line for unit in saved.units] == [2, 3]
    assert saved.units[0].sub_directorate == ""
    assert saved.units[0].code == "BNK"


# --- Upload and preview (services/bianca/org_imports.py) -------------------------------------

WHEN = date(2026, 12, 1)


def _file(rows, header=("Directorate", "Sub Directorate", "Group", "Code")) -> bytes:
    lines = [",".join(header)] + [",".join(part or "" for part in row) for row in rows]
    return "\n".join(lines).encode()


def _unit(*path, code=None, origin="hr"):
    row = organization.ensure_units(path, origin)[-1]
    row.code = code
    return row


def _upload(rows, source="hr"):
    actor = make_user(ALAN)
    imp = org_imports.upload(source, "units.csv", _file(rows), WHEN, "SK-1", actor)
    db.session.commit()
    return imp


def _kinds(imp):
    return [(row["kind"], row["level"]) for row in org_imports.preview(imp)]


def test_a_file_of_groups_brings_its_parents(app):
    imp = _upload([("Bank", "Ops", "Net", "")])
    assert _kinds(imp) == [
        ("new", "directorate"),
        ("new", "sub_directorate"),
        ("new", "org_group"),
    ]
    assert imp.status == "preview" and imp.counts["new"] == 3


def test_case_and_spaces_do_not_make_a_change(app):
    _unit("Bank", "Ops", "Tax")
    imp = _upload([(" bank ", " ops ", "TAX ", "")])
    assert org_imports.preview(imp) == []
    assert imp.counts["unchanged"] == 3


def test_a_full_file_closes_what_it_leaves_out_but_not_bia_units(app):
    _unit("Bank", "Ops", "Net")
    _unit("Bank", "Ops", "Tax")
    _unit("Bank", "Ops", "BiaOnly", origin="bia")
    imp = _upload([("Bank", "Ops", "Net", "")])
    (row,) = org_imports.preview(imp)
    assert (row["kind"], row["previous"]["org_group"]) == ("closed", "Tax")


def test_a_closed_directorate_is_one_row(app):
    _unit("Old", "A", "B")
    _unit("Bank")
    imp = _upload([("Bank", "", "", "")])
    assert _kinds(imp) == [("closed", "directorate")]


def test_the_same_code_pairs_a_rename(app):
    _unit("Bank", "Ops", code="OPS1")
    _unit("Bank", "Ops", "Net")
    imp = _upload([("Bank", "Operations", "", "OPS1"), ("Bank", "Operations", "Net", "")])
    (row,) = org_imports.preview(imp)
    assert row["kind"] == "rename" and row["level"] == "sub_directorate"
    assert row["previous"]["sub_directorate"] == "Ops"
    assert row["current"]["sub_directorate"] == "Operations"


def test_one_closed_and_one_new_under_a_parent_are_suggested(app):
    _unit("Bank", "Ops", "Net")
    _unit("Bank", "Ops", "Tax")
    imp = _upload([("Bank", "Ops", "Net", ""), ("Bank", "Ops", "Taxation", "")])
    rows = {row["kind"]: row for row in org_imports.preview(imp)}
    assert rows["closed"]["suggested_pair"] == rows["new"]["key"]
    assert rows["new"]["suggested_pair"] is None


def test_an_old_name_is_stale_not_new(app):
    _unit("Bank", "IT", "Infra")
    org_changes.record(("Bank", "IT", ""), ("Bank", "Tech", ""))
    db.session.commit()
    imp = _upload([("Bank", "IT", "Infra", "")])
    (row,) = org_imports.preview(imp)
    assert row["kind"] == "stale" and row["current"]["sub_directorate"] == "IT"
    assert row["stale"]["kind"] == "rename"
    assert row["stale"]["system"]["sub_directorate"] == "Tech"


@pytest.mark.parametrize(
    ("rows", "message"),
    [
        ([("Bank", "", "Net", "")], "Line 2: Group needs a Sub Directorate."),
        ([("", "Ops", "", "")], "Line 2: Sub Directorate needs a Directorate."),
        ([("Bank", "Ops", "", ""), ("bank", "OPS", "", "")], "Line 3: repeats line 2."),
        ([("A", "", "", "X1"), ("B", "", "", "x1")], "Line 3: code x1 is also on line 2."),
        ([], "The file has no units."),
    ],
)
def test_invalid_files_are_refused_with_the_line(app, rows, message):
    with pytest.raises(ValidationFailed) as refused:
        _upload(rows)
    assert refused.value.details == {"file": message}
    assert db.session.query(OrganizationImport).count() == 0


def test_a_file_without_the_template_columns_is_refused(app):
    with pytest.raises(ValidationFailed) as refused:
        org_imports.upload(
            "hr", "x.csv", _file([("a", "b")], header=("Name", "Parent")), WHEN, None, None
        )
    assert refused.value.details == {
        "file": "Use the template: Directorate, Sub Directorate, Group, Code."
    }


def test_only_one_open_import_per_source(app):
    _upload([("Bank", "", "", "")])
    with pytest.raises(Conflict):
        _upload([("Bank", "", "", "")])


def test_the_template_has_the_columns(app):
    from io import BytesIO

    from openpyxl import load_workbook

    sheet = load_workbook(BytesIO(org_imports.template())).active
    assert [cell.value for cell in sheet[1]] == list(org_imports.COLUMNS)


def test_the_workbook_demo_file_previews_five_changes(app):
    from app.services.bianca import org_demo

    org_demo.seed()
    db.session.commit()
    imp = org_imports.upload(
        "hr", "HR_reorganisasi_demo.xlsx", org_demo.reorganised_file(), WHEN, None, None
    )
    found = sorted((row["kind"], row["level"]) for row in org_imports.preview(imp))
    assert found == [
        ("closed", "org_group"),
        ("move", "org_group"),
        ("new", "org_group"),
        ("new", "sub_directorate"),
        ("rename", "sub_directorate"),
    ]
    org_demo.reset()
    db.session.commit()
