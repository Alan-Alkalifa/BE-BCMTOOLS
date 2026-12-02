"""Organization structure: HR and LDAP unit lists, their preview and confirmation."""

import io
from datetime import date

import pytest
from werkzeug.exceptions import Conflict

from app.errors import ValidationFailed
from app.extensions import db
from app.models import OrganizationImport, OrganizationImportUnit
from app.services.bianca import org_changes, org_imports, organization
from tests.conftest import ALAN, RINA, make_user, sign_in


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


# --- Confirm, discard and the API ------------------------------------------------------------

API = "/api/masterdata/organization"


def _post_file(client, rows, source="hr", **form):
    data = {
        "source": source,
        "file": (io.BytesIO(_file(rows)), "units.csv"),
        "effective_date": "2026-12-01",
        "reference": "SK-DIR/2026/040",
        **form,
    }
    return client.post(f"{API}/imports", data=data, content_type="multipart/form-data")


def _units(client):
    return {
        (r["directorate"], r["sub_directorate"], r["org_group"]): r
        for r in client.get(API, query_string={"details": 1}).json["items"]
    }


def _history(client):
    return client.get(f"{API}/changes").json["items"]


def _reader():
    """A role that reads the structure but cannot change it."""
    from app.models import Permission, Role

    role = Role(code="structure_reader", name="Structure reader")
    role.permissions = [
        db.session.scalars(db.select(Permission).filter_by(code="masterdata.access")).one()
    ]
    db.session.add(role)
    db.session.commit()


def test_hr_can_upload_preview_and_confirm_a_file(client):
    _unit("Bank", "Ops", "Net")
    _unit("Bank", "Ops", "Tax")
    db.session.commit()
    sign_in(client, ALAN, roles=("administrator",))
    uploaded = _post_file(client, [("Bank", "Ops", "Net", ""), ("Bank", "Ops", "Lab", "")])
    assert uploaded.status_code == 201, uploaded.json
    assert sorted(row["kind"] for row in uploaded.json["rows"]) == ["closed", "new"]
    assert uploaded.json["status"] == "preview" and "file" not in uploaded.json

    confirmed = client.post(f"{API}/imports/{uploaded.json['id']}/confirm", json={})
    assert confirmed.status_code == 200, confirmed.json
    assert confirmed.json["status"] == "confirmed"
    assert confirmed.json["confirmed_by"]["name"] == ALAN["name"]
    units = _units(client)
    assert units[("Bank", "Ops", "Lab")]["origin"] == "hr"
    assert units[("Bank", "Ops", "Tax")]["available"] is False
    history = _history(client)
    assert {item["source"] for item in history} == {"hr_import"}
    assert {item["reference"] for item in history} == {"SK-DIR/2026/040"}
    assert {item["effective_date"] for item in history} == {"2026-12-01"}
    again = client.post(f"{API}/imports/{uploaded.json['id']}/confirm", json={})
    assert again.status_code == 409
    assert client.get(f"{API}/imports/{uploaded.json['id']}").json["rows"] == []


def test_an_unchecked_row_is_not_applied(client):
    _unit("Bank", "Ops", "Net")
    _unit("Bank", "Ops", "Tax")
    db.session.commit()
    sign_in(client, ALAN, roles=("administrator",))
    imp = _post_file(client, [("Bank", "Ops", "Net", ""), ("Bank", "Ops", "Lab", "")]).json
    closed = next(row for row in imp["rows"] if row["kind"] == "closed")
    response = client.post(f"{API}/imports/{imp['id']}/confirm", json={"skip": [closed["key"]]})
    assert response.status_code == 200, response.json
    assert _units(client)[("Bank", "Ops", "Tax")]["available"] is True
    assert [item["kind"] for item in _history(client)] == ["new"]


def test_a_pair_turns_a_closed_and_a_new_unit_into_a_rename(client):
    _unit("Bank", "Ops", "Net")
    pay = _unit("Bank", "Ops", "Pay")
    pay.description = "Payroll team"
    db.session.commit()
    sign_in(client, ALAN, roles=("administrator",))
    imp = _post_file(client, [("Bank", "Ops", "Net", ""), ("Bank", "Ops", "Payroll", "")]).json
    found = {row["kind"]: row for row in imp["rows"]}
    pair = {"closed": found["closed"]["key"], "new": found["new"]["key"]}
    assert found["closed"]["suggested_pair"] == pair["new"]
    response = client.post(f"{API}/imports/{imp['id']}/confirm", json={"pairs": [pair]})
    assert response.status_code == 200, response.json
    assert [(i["kind"], i["current"]["org_group"]) for i in _history(client)] == [
        ("rename", "Payroll")
    ]
    assert _units(client)[("Bank", "Ops", "Payroll")]["description"] == "Payroll team"


def test_a_pair_must_join_a_closed_and_a_new_row(client):
    _unit("Bank", "Ops", "Net")
    db.session.commit()
    sign_in(client, ALAN, roles=("administrator",))
    imp = _post_file(client, [("Bank", "Ops", "Lab", "")]).json
    new = next(row for row in imp["rows"] if row["kind"] == "new")
    pairs = [{"closed": new["key"], "new": "x"}]
    bad = client.post(f"{API}/imports/{imp['id']}/confirm", json={"pairs": pairs})
    assert bad.status_code == 422 and "pairs" in bad.json["details"]


def test_a_change_after_the_preview_needs_a_new_upload(client):
    _unit("Bank", "Ops", "Net")
    db.session.commit()
    sign_in(client, ALAN, roles=("administrator",))
    imp = _post_file(client, [("Bank", "Ops", "Net", ""), ("Bank", "Ops", "Lab", "")]).json
    made = client.post(f"{API}/changes", json={"current": {"directorate": "Else"}})
    assert made.status_code == 201
    stale = client.post(f"{API}/imports/{imp['id']}/confirm", json={})
    assert stale.status_code == 409
    assert "Upload the file again" in stale.json["message"]
    assert client.get(f"{API}/imports/{imp['id']}").json["status"] == "preview"


def test_confirming_a_closing_calls_the_bia_hook_once(client, monkeypatch):
    from app.services.bianca import org_impact

    _unit("Old", "A", "B")
    _unit("Bank")
    db.session.commit()
    calls = []
    monkeypatch.setattr(org_impact, "structure_changed", lambda change, found: calls.append(change))
    sign_in(client, ALAN, roles=("administrator",))
    imp = _post_file(client, [("Bank", "", "", "")]).json
    assert client.post(f"{API}/imports/{imp['id']}/confirm", json={}).status_code == 200
    assert [(change.kind, change.level) for change in calls] == [("closed", "directorate")]
    assert _units(client)[("Old", "A", "B")]["available"] is False


def test_a_discarded_import_changes_nothing(client):
    _unit("Bank", "Ops", "Net")
    db.session.commit()
    sign_in(client, ALAN, roles=("administrator",))
    imp = _post_file(client, [("Bank", "", "", "")]).json
    response = client.post(f"{API}/imports/{imp['id']}/discard")
    assert response.status_code == 200 and response.json["status"] == "discarded"
    assert _units(client)[("Bank", "Ops", "Net")]["available"] is True
    assert client.post(f"{API}/imports/{imp['id']}/discard").status_code == 409
    # The next file can come in once the open one is gone.
    assert _post_file(client, [("Bank", "Ops", "Net", "")]).status_code == 201


def test_imports_need_the_right_permission(client):
    sign_in(client, ALAN, roles=("administrator",))
    imp = _post_file(client, [("Bank", "", "", "")]).json
    sign_in(client, RINA)
    assert client.get(f"{API}/imports").status_code == 403
    _reader()
    sign_in(client, RINA, roles=("structure_reader",))
    assert client.get(f"{API}/imports").status_code == 200
    assert client.get(f"{API}/imports/{imp['id']}").status_code == 200
    assert client.get(f"{API}/imports/template.xlsx").status_code == 200
    assert _post_file(client, [("X", "", "", "")]).status_code == 403
    assert client.post(f"{API}/imports/{imp['id']}/confirm", json={}).status_code == 403
    assert client.post(f"{API}/imports/{imp['id']}/discard").status_code == 403
    assert client.get(f"{API}/imports/{imp['id']}/file").status_code == 403


def test_the_original_file_can_be_downloaded(client):
    sign_in(client, ALAN, roles=("administrator",))
    imp = _post_file(client, [("Bank", "", "", "")]).json
    response = client.get(f"{API}/imports/{imp['id']}/file")
    assert response.status_code == 200
    assert response.data == _file([("Bank", "", "", "")])
    assert "units.csv" in response.headers["Content-Disposition"]
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    listed = client.get(f"{API}/imports").json
    assert listed["total"] == 1 and listed["items"][0]["file_name"] == "units.csv"


def test_upload_checks_the_form(client):
    sign_in(client, ALAN, roles=("administrator",))
    assert _post_file(client, [("Bank", "", "", "")], source="ldap").status_code == 422
    no_date = _post_file(client, [("Bank", "", "", "")], effective_date="")
    assert no_date.status_code == 422 and "effective_date" in no_date.json["details"]
    bad_line = _post_file(client, [("Bank", "", "Net", "")])
    assert bad_line.status_code == 422
    assert bad_line.json["details"]["file"] == "Line 2: Group needs a Sub Directorate."


def test_upload_and_confirm_are_audited(client):
    from app.models import AuditEvent

    sign_in(client, ALAN, roles=("administrator",))
    first = _post_file(client, [("Bank", "", "", "")]).json
    client.post(f"{API}/imports/{first['id']}/confirm", json={})
    second = _post_file(client, [("Bank", "", "", "")]).json
    client.post(f"{API}/imports/{second['id']}/discard")
    events = set(db.session.scalars(db.select(AuditEvent.event)))
    assert {
        "admin.organization.import_pending",
        "admin.organization.import_confirmed",
        "admin.organization.import_discarded",
    } <= events


def test_unchecking_a_new_unit_leaves_out_the_units_under_it(client):
    _unit("Bank")
    db.session.commit()
    sign_in(client, ALAN, roles=("administrator",))
    imp = _post_file(client, [("Bank", "", "", ""), ("Retail", "Cards", "Debit", "")]).json
    top = next(row for row in imp["rows"] if row["kind"] == "new" and row["level"] == "directorate")
    response = client.post(f"{API}/imports/{imp['id']}/confirm", json={"skip": [top["key"]]})
    assert response.status_code == 200, response.json
    assert not any(path[0] == "Retail" for path in _units(client))
    assert response.json["counts"]["applied"] == 0


def test_a_pair_compares_the_units_under_it_by_the_new_name(client):
    _unit("Bank", "Ops", "Net")
    _unit("Bank", "Ops", "Gone")
    db.session.commit()
    sign_in(client, ALAN, roles=("administrator",))
    imp = _post_file(client, [("Bank", "Operations", "Net", "")]).json
    found = {(row["kind"], row["level"]): row for row in imp["rows"]}
    pair = {
        "closed": found[("closed", "sub_directorate")]["key"],
        "new": found[("new", "sub_directorate")]["key"],
    }
    response = client.post(f"{API}/imports/{imp['id']}/confirm", json={"pairs": [pair]})
    assert response.status_code == 200, response.json
    units = _units(client)
    assert units[("Bank", "Operations", "Net")]["available"] is True
    assert units[("Bank", "Operations", "Gone")]["available"] is False
    assert sorted(i["kind"] for i in _history(client)) == ["closed", "rename"]
