"""Organization structure history: recorded changes, details that follow them, HR detection."""

import io

from openpyxl import load_workbook

from app.extensions import db
from app.models import BiancaAssessment, OrganizationDetected, OrganizationUnit
from tests.bianca.periods import made_last_year
from tests.conftest import (
    ALAN,
    RINA,
    assert_search_filters_filled,
    make_user,
    sign_in,
)

API = "/api/masterdata/organization"
OPS = {"directorate": "Bank", "sub_directorate": "Ops", "org_group": "Net"}


def path(directorate="", sub_directorate="", org_group=""):
    return {
        "directorate": directorate,
        "sub_directorate": sub_directorate,
        "org_group": org_group,
    }


def people(count, start=0, **unit):
    return [
        make_user({"email": f"p{n}@example.co.id", "name": f"Person {n}"}, **unit)
        for n in range(start, start + count)
    ]


def changes(client, **query):
    return client.get(f"{API}/changes", query_string=query).json["items"]


def test_a_recorded_move_takes_the_details_but_not_the_bia(client):
    people(2, **OPS)
    owner = make_user(RINA, **OPS)
    sign_in(client, ALAN, roles=("administrator",))
    unit = {**OPS, "code": "NET", "owner_id": owner.id, "description": "Network team"}
    assert client.put(API, json={"path": OPS, "unit": unit}).status_code == 200
    bia = client.post("/api/bianca/assessments", json=OPS)
    assert bia.status_code == 201, bia.json

    moved = path("Bank", "Infra", "Net")
    body = {"previous": OPS, "current": moved, "effective_date": "2026-10-01", "reference": "SK-7"}
    response = client.post(f"{API}/changes", json=body)
    assert response.status_code == 201, response.json
    assert response.json["kind"] == "move" and response.json["level"] == "org_group"
    assert response.json["source"] == "manual"

    rows = {
        (r["directorate"], r["sub_directorate"], r["org_group"]): r
        for r in client.get(API, query_string={"details": 1}).json["items"]
    }
    after = rows[("Bank", "Infra", "Net")]
    assert after["code"] == "NET" and after["owner"]["id"] == owner.id
    assert after["waiting_hr"] is True and after["source"] == "hr"
    assert rows[("Bank", "Ops", "Net")]["code"] is None
    assert rows[("Bank", "Ops", "Net")]["employees"] == 3
    assert client.get(f"/api/bianca/assessments/{bia.json['id']}").json["sub_directorate"] == "Ops"

    history = changes(client)
    assert [item["reference"] for item in history] == ["SK-7"]
    assert history[0]["previous"] == OPS and history[0]["current"] == moved

    # Back again is fine (no details there); onto a unit with its own details is not.
    other = path("Bank", "Ops", "Pay")
    assert client.post(API, json={**other, "code": "PAY"}).status_code == 201
    clash = client.post(f"{API}/changes", json={"previous": moved, "current": other})
    assert clash.status_code == 409
    assert db.session.scalar(db.select(OrganizationUnit).filter_by(code="NET")).org_group == "Net"


def test_the_kind_is_derived_and_checked(client):
    sign_in(client, ALAN, roles=("administrator",))
    send = lambda prev, cur: client.post(f"{API}/changes", json={"previous": prev, "current": cur})  # noqa: E731
    assert send(path("A", "B"), path("A", "C")).json["kind"] == "rename"
    assert send(path("A", "B"), path("D", "B")).json["kind"] == "move"
    assert send(None, path("E")).json["kind"] == "new"
    assert send(path("F"), None).json["kind"] == "closed"
    assert send(path("A", "B"), path("a", "b ")).status_code == 422
    assert send(path("A", "B"), path("A", "B", "C")).status_code == 422
    assert send(None, None).status_code == 422
    assert send(path("", "B"), None).status_code == 422
    assert [item["kind"] for item in changes(client, kind="move")] == ["move"]
    # The changed level: the closed and new directorates, not the sub directorate changes.
    assert {item["kind"] for item in changes(client, level="directorate")} == {"new", "closed"}
    assert len(changes(client, level="sub_directorate")) == 2
    assert len(changes(client, level="nonsense")) == 4


def test_the_edit_form_writes_history_and_a_unit_keeps_its_past(client):
    sign_in(client, ALAN, roles=("administrator",))
    for unit in (path("New"), path("New", "Area"), path("New", "Area", "Team")):
        assert client.post(API, json=unit).status_code == 201
    renamed = client.put(API, json={"path": path("New"), "unit": path("Renamed")})
    assert renamed.status_code == 200, renamed.json
    closed = client.put(
        API,
        json={
            "path": path("Renamed", "Area"),
            "unit": {**path("Renamed", "Area"), "is_active": False},
        },
    )
    assert closed.status_code == 200, closed.json

    kinds = [item["kind"] for item in changes(client)]
    assert sorted(kinds) == ["closed", "new", "new", "new", "rename"]
    team = changes(
        client, unit_directorate="Renamed", unit_sub_directorate="Area", unit_org_group="Team"
    )
    assert sorted(item["kind"] for item in team) == ["closed", "new", "new", "new", "rename"]
    other = changes(client, unit_directorate="Other")
    assert other == []


def _hr_file(rows):
    lines = ["NIP,Emp Name,Directorate,Sub Directorate,Group,Email Address"]
    lines += [f"{n},Person {n},{d},{s},{g},p{n}@example.co.id" for n, (d, s, g) in rows]
    return "\n".join(lines).encode()


def _import(client, rows, dry_run=False):
    response = client.post(
        "/api/admin/users/import" + ("?dry_run=1" if dry_run else ""),
        data={"file": (io.BytesIO(_hr_file(rows)), "hr.csv")},
        content_type="multipart/form-data",
    )
    assert response.status_code == 200, response.json
    return response.json


def _pending(client):
    return client.get(f"{API}/detected").json["items"]


def test_an_hr_import_proposes_a_group_move(client):
    for n in range(10):
        make_user(
            {"email": f"p{n}@example.co.id", "name": f"Person {n}"}, employee_id=str(n), **OPS
        )
    for n in range(10, 12):
        make_user(
            {"email": f"p{n}@example.co.id", "name": f"Person {n}"},
            employee_id=str(n),
            **{**OPS, "org_group": "Pay"},
        )
    sign_in(client, ALAN, roles=("administrator",))
    rows = [(n, ("Bank", "Infra", "Net") if n < 8 else ("Bank", "Ops", "Net")) for n in range(10)]
    rows += [(n, ("Bank", "Ops", "Pay")) for n in range(10, 12)]

    assert _import(client, rows, dry_run=True)["detected"] == 0
    assert _pending(client) == []
    assert _import(client, rows)["detected"] == 2
    found = {(item["kind"], item["level"]): item for item in _pending(client)}
    move = found[("move", "org_group")]
    assert move["previous"] == OPS and move["current"] == path("Bank", "Infra", "Net")
    assert (move["people_moved"], move["people_total"]) == (8, 10)
    assert ("new", "sub_directorate") in found
    # No running BIA on the moved group; a new unit reaches none by definition.
    assert move["bia_impact"] == 0
    assert found[("new", "sub_directorate")]["bia_impact"] is None

    # The same import again finds nothing new; nothing is added twice.
    _import(client, rows)
    assert db.session.query(OrganizationDetected).count() == 2

    sign_in(client, RINA)
    assert client.post(f"{API}/detected/{move['id']}/confirm", json={}).status_code == 403
    sign_in(client, ALAN, roles=("administrator",))
    confirmed = client.post(
        f"{API}/detected/{move['id']}/confirm", json={"effective_date": "2026-11-01"}
    )
    assert confirmed.status_code == 201, confirmed.json
    assert confirmed.json["source"] == "hr_import" and confirmed.json["kind"] == "move"
    assert client.post(f"{API}/detected/{move['id']}/confirm", json={}).status_code == 409
    other = found[("new", "sub_directorate")]
    assert client.post(f"{API}/detected/{other['id']}/dismiss").status_code == 200
    assert _pending(client) == []
    assert [item["source"] for item in changes(client)] == ["hr_import"]


def test_an_hr_import_proposes_a_sub_directorate_rename_once(client):
    for n in range(4):
        group = "Net" if n < 2 else "Pay"
        make_user(
            {"email": f"p{n}@example.co.id", "name": f"Person {n}"},
            employee_id=str(n),
            **{**OPS, "org_group": group},
        )
    sign_in(client, ALAN, roles=("administrator",))
    rows = [(n, ("Bank", "Operations", "Net" if n < 2 else "Pay")) for n in range(4)]
    assert _import(client, rows)["detected"] == 1
    (item,) = _pending(client)
    assert item["kind"] == "rename" and item["level"] == "sub_directorate"
    assert item["current"] == path("Bank", "Operations")


def test_reading_and_exporting_the_history_needs_master_data_access(client):
    sign_in(client, ALAN, roles=("administrator",))
    client.post(f"{API}/changes", json={"previous": path("A"), "current": path("B")})
    export = client.get(f"{API}/changes/export.xlsx")
    assert export.status_code == 200
    sheet = load_workbook(io.BytesIO(export.data)).active
    header = [cell.value for cell in sheet[5]]
    assert header[3:9] == [
        "Previous directorate",
        "Previous sub directorate",
        "Previous group",
        "Current directorate",
        "Current sub directorate",
        "Current group",
    ]
    assert [cell.value for cell in sheet[6]][1:5] == ["Rename", "Directorate", "A", None]
    assert sheet.cell(6, 7).value == "B" and sheet.cell(6, 7).font.bold
    sign_in(client, RINA)
    assert client.get(f"{API}/changes").status_code == 403
    assert client.post(f"{API}/changes", json={"current": path("C")}).status_code == 403


def test_the_workbook_demo_shows_five_detected_changes(client):
    from app.services.bianca import org_demo

    org_demo.seed()
    db.session.commit()
    assert_search_filters_filled("demo.org.%@example.co.id")
    sign_in(client, ALAN, roles=("administrator",))
    assert len(changes(client)) == 3
    response = client.post(
        "/api/admin/users/import",
        data={"file": (io.BytesIO(org_demo.reorganised_file()), "HR_reorganisasi_demo.xlsx")},
        content_type="multipart/form-data",
    )
    assert response.status_code == 200, response.json
    assert response.json["detected"] == 5
    rows = {
        (r["directorate"], r["sub_directorate"], r["org_group"]): r
        for r in client.get(API, query_string={"details": 1}).json["items"]
    }
    left = rows[(org_demo.OPS, org_demo.IT, "")]
    assert left["left_hr"] is True and left["waiting_hr"] is False and left["code"] == "IT"
    found = sorted((item["kind"], item["level"]) for item in _pending(client))
    assert found == [
        ("closed", "org_group"),
        ("move", "org_group"),
        ("new", "org_group"),
        ("new", "sub_directorate"),
        ("rename", "sub_directorate"),
    ]
    org_demo.reset()
    db.session.commit()
    assert changes(client) == [] and _pending(client) == []


def test_a_change_finds_the_running_bias_and_calls_the_bia_hook(client, monkeypatch):
    from app.services.bianca import org_impact

    people(1, **OPS)
    sign_in(client, ALAN, roles=("administrator",))
    other = {**OPS, "org_group": "Pay"}
    assert client.post(API, json=other).status_code == 201
    bias = []
    for unit in (OPS, OPS, other):  # two of OPS: the first made last year (one a period)
        bias.append(client.post("/api/bianca/assessments", json=unit).json)
        if len(bias) == 1:
            made_last_year(bias[0]["id"])
    final = db.session.get(BiancaAssessment, bias[1]["id"])
    final.status = "final"
    db.session.commit()

    # The sub directorate holds both groups: both running BIAs, not the final one.
    impact = client.get(f"{API}/impact", query_string=path("Bank", "Ops")).json
    assert impact["total"] == 2
    assert {item["id"] for item in impact["items"]} == {bias[0]["id"], bias[2]["id"]}
    assert client.get(f"{API}/impact", query_string=OPS).json["total"] == 1

    calls = []
    monkeypatch.setattr(
        org_impact, "structure_changed", lambda change, found: calls.append((change.kind, found))
    )
    body = {"previous": path("Bank", "Ops"), "current": path("Bank", "Operations")}
    assert client.post(f"{API}/changes", json=body).status_code == 201
    assert client.post(f"{API}/changes", json={"current": path("Brand new")}).status_code == 201
    assert [(kind, sorted(b.id for b in found)) for kind, found in calls] == [
        ("rename", sorted([bias[0]["id"], bias[2]["id"]]))
    ]
    # The hook is the BIA module's: on its own it leaves the BIAs as they are.
    assert db.session.get(BiancaAssessment, bias[0]["id"]).status == "draft"


def test_the_first_import_and_known_changes_are_not_proposed(client):
    sign_in(client, ALAN, roles=("administrator",))
    rows = [(n, ("Bank", "Ops", "Net")) for n in range(3)]
    assert _import(client, rows)["detected"] == 0

    # An administrator made the unit and recorded the move before HR caught up.
    assert client.post(API, json=path("Bank", "Infra")).status_code == 201
    assert client.post(API, json=path("Bank", "Infra", "Lab")).status_code == 201
    moved = {"previous": OPS, "current": path("Bank", "Infra", "Net")}
    assert client.post(f"{API}/changes", json=moved).status_code == 201
    rows = [(n, ("Bank", "Infra", "Net")) for n in range(3)] + [(9, ("Bank", "Infra", "Lab"))]
    _import(client, rows)
    assert _pending(client) == []


def test_bcm_admin_keeps_the_structure(client):
    sign_in(client, RINA, roles=("bcm_admin",))
    assert client.post(f"{API}/changes", json={"current": path("Made by BCM")}).status_code == 201
    assert client.get(f"{API}/detected").status_code == 200
