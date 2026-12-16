"""Organization structure history: recorded changes, details that follow them, HR detection."""

import io

from openpyxl import load_workbook

from app.extensions import db
from app.models import BiancaAssessment, OrganizationUnit
from tests.bianca.periods import made_last_year
from tests.conftest import ALAN, RINA, make_user, sign_in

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
    assert after["origin"] == "manual" and after["available"] is True
    # The structure moved the unit; the people stay where HR has them until HR catches up.
    assert after["employees"] == 0
    assert ("Bank", "Ops", "Net") not in rows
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


def _units(client):
    return {
        (r["directorate"], r["sub_directorate"], r["org_group"]): r
        for r in client.get(API, query_string={"details": 1}).json["items"]
    }


def test_users_import_no_longer_changes_the_structure(client):
    people(1, **OPS)
    sign_in(client, ALAN, roles=("administrator",))
    result = _import(client, [(1, ("Bank", "Ops", "Net")), (2, ("Bank", "Ops", "Lab"))])
    assert ("Bank", "Ops", "Lab") not in _units(client)
    assert _pending(client) == []
    assert result["detected"] == 0 and result["unit_warnings"] == 1
    remarks = {row["email"]: row["remark"] for row in result["rows"]}
    assert remarks["p2@example.co.id"] == "Unit not in the organization structure"
    assert remarks["p1@example.co.id"] != "Unit not in the organization structure"


def test_a_unit_without_people_stays_in_the_structure(client):
    sign_in(client, ALAN, roles=("administrator",))
    for unit in (path("New"), path("New", "Area"), path("New", "Area", "Team")):
        assert client.post(API, json=unit).status_code == 201
    team = _units(client)[("New", "Area", "Team")]
    assert team["origin"] == "manual" and team["employees"] == 0 and team["available"] is True


def test_closing_a_directorate_closes_everything_under_it(client):
    people(1, **OPS)
    sign_in(client, ALAN, roles=("administrator",))
    assert client.post(f"{API}/changes", json={"previous": path("Bank")}).status_code == 201
    units = _units(client)
    assert [units[key]["available"] for key in sorted(units)] == [False, False, False]
    assert [item["kind"] for item in changes(client)] == ["closed"]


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
    # With the hook replaced, the BIAs stay as they are (test_org_impact.py tests the real one).
    assert db.session.get(BiancaAssessment, bias[0]["id"]).status == "draft"


def test_bcm_admin_keeps_the_structure(client):
    sign_in(client, RINA, roles=("bcm_admin",))
    assert client.post(f"{API}/changes", json={"current": path("Made by BCM")}).status_code == 201
    assert client.get(f"{API}/detected").status_code == 200


def test_monitoring_detail_exposes_organization_unit_status_and_change_timeline(client):
    people(1, **OPS)
    viewer = {"email": "viewer-org@example.co.id", "name": "Org Viewer"}
    make_user(viewer, roles=("bcm_user",), **OPS)
    sign_in(client, ALAN, roles=("administrator",))
    assert client.put(API, json={"path": OPS, "unit": {**OPS, "code": "NET"}}).status_code == 200
    bia = client.post("/api/bianca/assessments", json=OPS)
    assert bia.status_code == 201, bia.json
    bia_id = bia.json["id"]

    # Unrelated branch change should not leak into OPS's timeline.
    other = path("Bank", "OtherSub", "Unrelated")
    assert (
        client.post(f"{API}/changes", json={"current": other, "reference": "SK-OTHER"}).status_code
        == 201
    )

    # Rename the directorate, then move+rename the group; both touch the BIA's unit lineage.
    assert (
        client.post(
            f"{API}/changes",
            json={
                "previous": path("Bank"),
                "current": path("Bank Group"),
                "effective_date": "2026-10-01",
                "reference": "SK-DIR-1",
            },
        ).status_code
        == 201
    )
    assert (
        client.post(
            f"{API}/changes",
            json={
                "previous": path("Bank Group", "Ops", "Net"),
                "current": path("Bank Group", "Infra", "Net Core"),
                "effective_date": "2026-10-15",
                "reference": "SK-GRP-2",
                "note": "Consolidated under Infrastructure",
            },
        ).status_code
        == 201
    )

    sign_in(client, viewer, roles=("bcm_user",))
    assert client.get(f"{API}/changes").status_code == 403

    res = client.get(f"/api/bianca/monitoring/assessments/{bia_id}")
    assert res.status_code == 200, res.json
    data = res.json
    assert data["status"] == "draft"
    assert data["needs_update"] is True
    assert data["needs_update_reason"]
    unit = data["organization_unit"]
    assert unit == {
        "directorate": "Bank Group",
        "sub_directorate": "Infra",
        "org_group": "Net Core",
        "code": "NET",
        "origin": "manual",
        "description": None,
        "is_active": True,
        "exists": True,
        "path_changed": True,
    }
    refs = [c["reference"] for c in data["org_changes"]]
    assert "SK-DIR-1" in refs
    assert "SK-GRP-2" in refs
    assert "SK-OTHER" not in refs

    # Closing the unit updates is_active to False and adds the closed event to the timeline.
    sign_in(client, ALAN, roles=("administrator",))
    assert (
        client.post(
            f"{API}/changes",
            json={
                "previous": path("Bank Group", "Infra", "Net Core"),
                "effective_date": "2026-11-01",
                "reference": "SK-CLOSE-3",
            },
        ).status_code
        == 201
    )
    sign_in(client, viewer, roles=("bcm_user",))
    closed_res = client.get(f"/api/bianca/monitoring/assessments/{bia_id}")
    assert closed_res.status_code == 200
    assert closed_res.json["status"] == "cancelled"
    assert closed_res.json["organization_unit"]["is_active"] is False
    assert closed_res.json["org_changes"][0]["reference"] == "SK-CLOSE-3"
    assert closed_res.json["org_changes"][0]["kind"] == "closed"
