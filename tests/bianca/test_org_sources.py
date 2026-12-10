"""Organization structure, directory and HR data (D94, D97, D98; spec
docs/dev-plan/specs/2026-12-10-struktur-organisasi-fase-2.md): uploads, proposed unit changes,
the safeguard and the Unit check."""

import io

from app.extensions import db
from app.models import AuditEvent, OrganizationChange, OrgUnitOverride
from app.services.bianca import org_sources, organization
from tests.conftest import ALAN, RINA, sign_in

API = "/api/masterdata/organization"
HEADER = "No,NIP,Emp Name,Directorate,Sub Directorate,Group,Email Address"


def csv_file(people) -> bytes:
    """people: [(nip, name, directorate, sub_directorate, group)] as an HR export."""
    lines = [HEADER]
    for number, (nip, name, *unit) in enumerate(people, start=1):
        lines.append(",".join([str(number), nip, name, *unit, f"{nip}@example.co.id"]))
    return "\n".join(lines).encode()


def upload(client, source, people, name="export.csv"):
    data = {"file": (io.BytesIO(csv_file(people)), name)}
    return client.post(f"{API}/sources/{source}", data=data, content_type="multipart/form-data")


def staff(count, unit, start=0):
    return [(f"N{n:04d}", f"Person {n}", *unit) for n in range(start, start + count)]


def add(client, *names):
    body = dict(zip(organization.FIELDS, (*names, "", ""), strict=False))
    response = client.post(API, json=body)
    assert response.status_code == 201, response.json


def proposals(client):
    return client.get(f"{API}/detected").json["items"]


def events(name):
    return db.session.scalars(db.select(AuditEvent).where(AuditEvent.event == name)).all()


OPS = ("Bank", "Ops", "Retail Ops")


def make_structure(client):
    """Bank › Ops › Retail Ops and ten Groups a person made (never proposed closed), plus one
    Group from the directory (`ldap`), which can be."""
    for names in (("Bank",), ("Bank", "Ops"), OPS):
        add(client, *names)
    for n in range(10):
        add(client, "Bank", "Ops", f"Team {n}")
    add(client, "Bank", "Ops", "Old desk")
    organization.unit_at(("Bank", "Ops", "Old desk")).origin = "ldap"
    db.session.commit()


def everyone_else():
    return [person for n in range(10) for person in staff(1, ("Bank", "Ops", f"Team {n}"), 100 + n)]


def test_the_plan_follows_people_and_lets_the_units_under_a_renamed_one_follow():
    structure = {("A", "", ""): "ldap", ("A", "S", ""): "ldap", ("A", "S", "G"): "ldap"}
    before = {f"n{i}": ("A", "S", "G") for i in range(3)}
    renamed = org_sources.plan(before, {n: ("B", "S", "G") for n in before}, structure)
    assert [(p["kind"], p["level"], p["previous"], p["current"]) for p in renamed] == [
        ("rename", "directorate", ("A", "", ""), ("B", "", ""))
    ]
    moved = org_sources.plan(before, {n: ("A", "T", "G") for n in before}, structure)
    assert [(p["kind"], p["previous"], p["current"]) for p in moved] == [
        ("rename", ("A", "S", ""), ("A", "T", ""))
    ]
    # Fewer than half went the same way: closed and new, a person decides.
    split = {"n0": ("A", "S", "X"), "n1": ("A", "S", "Y"), "n2": ("A", "S", "Z")}
    kinds = sorted((p["kind"], p["current"][2]) for p in org_sources.plan(before, split, structure))
    assert kinds == [("closed", ""), ("new", "X"), ("new", "Y"), ("new", "Z")]
    # A unit a person or the BIA made is never proposed closed.
    kept = {**structure, ("A", "S", "G"): "manual"}
    assert [p["kind"] for p in org_sources.plan(before, split, kept)] == ["new", "new", "new"]


def test_a_directory_upload_proposes_unit_changes_and_a_confirmation_records_them(client):
    sign_in(client, ALAN, roles=("administrator",))
    make_structure(client)
    first = everyone_else() + staff(4, OPS) + staff(1, ("Bank", "Ops", "Payments"), 4)
    response = upload(client, "directory", first)
    assert response.status_code == 201, response.json
    assert response.json["people"] == 15 and response.json["warning"] is None
    kinds = {
        (row["kind"], row["current"]["org_group"] or row["previous"]["org_group"])
        for row in proposals(client)
    }
    assert kinds == {("new", "Payments"), ("closed", "Old desk")}

    # Three of Retail Ops' four people now work in Retail Banking Operations.
    second = (
        everyone_else()
        + staff(3, ("Bank", "Ops", "Retail Banking Operations"))
        + staff(2, ("Bank", "Ops", "Payments"), 3)
    )
    assert upload(client, "directory", second).status_code == 201
    pending = proposals(client)
    assert len(pending) == 3  # the first upload's proposals were replaced
    rename = next(row for row in pending if row["kind"] == "rename")
    assert rename["previous"]["org_group"] == "Retail Ops"
    assert rename["current"]["org_group"] == "Retail Banking Operations"
    assert (rename["people_moved"], rename["people_total"]) == (3, 4)
    assert rename["upload_id"] is not None

    confirmed = client.post(f"{API}/detected/{rename['id']}/confirm", json={})
    assert confirmed.status_code == 201, confirmed.json
    assert confirmed.json["source"] == "ldap_import"
    assert organization.unit_at(("Bank", "Ops", "Retail Banking Operations")).origin == "ldap"
    assert db.session.scalar(db.select(OrganizationChange).filter_by(source="ldap_import"))

    # The structure changed since the proposal: Payments was made by hand.
    new = next(row for row in pending if row["kind"] == "new")
    add(client, "Bank", "Ops", "Payments")
    stale = client.post(f"{API}/detected/{new['id']}/confirm", json={})
    assert stale.status_code == 409
    assert len(events("admin.organization.source_uploaded")) == 2


def test_no_changes_are_proposed_when_too_many_units_would_close(client):
    sign_in(client, ALAN, roles=("administrator",))
    for names in (("Bank",), ("Bank", "Ops"), ("Bank", "Ops", "A"), ("Bank", "Ops", "B")):
        add(client, *names)
    for names in (("Bank", "Ops", "A"), ("Bank", "Ops", "B")):
        organization.unit_at(names).origin = "ldap"
    db.session.commit()
    response = upload(client, "directory", staff(2, ("Bank", "Ops", "C")))
    assert response.status_code == 201
    assert "more than 10%" in response.json["warning"]
    assert proposals(client) == []


def test_a_file_without_the_hr_columns_or_with_a_nip_twice_is_refused(client):
    sign_in(client, ALAN, roles=("administrator",))
    bad = {"file": (io.BytesIO(b"Name,Unit\nA,B\n"), "export.csv")}
    refused = client.post(f"{API}/sources/hr", data=bad, content_type="multipart/form-data")
    assert refused.status_code == 422
    assert refused.json["details"]["file"] == (
        "The file needs the HR columns, at least NIP and Directorate."
    )
    twice = upload(client, "hr", staff(1, ("Bank", "", "")) * 2)
    assert twice.status_code == 422 and "repeats line 2" in twice.json["details"]["file"]
    other = upload(client, "payroll", staff(1, ("Bank", "", "")))
    assert other.status_code == 422
    pdf = {"file": (io.BytesIO(b"%PDF"), "export.pdf")}
    assert (
        client.post(f"{API}/sources/hr", data=pdf, content_type="multipart/form-data").status_code
        == 422
    )


def test_the_unit_check_compares_units_and_a_bcm_admin_can_choose_the_hr_unit(client):
    sign_in(client, ALAN, roles=("administrator",))
    for names in (("Bank",), ("Bank", "Ops"), OPS, ("Bank", "Ops", "Payments"), ("Retail",)):
        add(client, *names)
    directory = [
        ("N1", "Andi", *OPS),
        ("N2", "Bunga", *OPS),
        ("N3", "Citra", "Bank", "Ops", "Payments"),
    ]
    hr = [
        ("N1", "Andi", "Bank", "Ops", "Payments"),
        ("N2", "Bunga", *OPS),
        ("N3", "Citra", "Retail", "", ""),
        ("N9", "Only in HR", *OPS),
    ]
    assert upload(client, "directory", directory).status_code == 201
    assert upload(client, "hr", hr).status_code == 201

    rows = client.get(f"{API}/unit-check").json
    assert [(row["nip"], row["level"], row["used"]) for row in rows["items"]] == [
        ("N1", "org_group", "directory"),
        ("N3", "directorate", "directory"),
    ]
    assert rows["directory"]["people"] == 3 and rows["hr"]["people"] == 4

    no_reason = client.post(f"{API}/unit-check/N1/use-hr", json={"reason": "  "})
    assert no_reason.status_code == 422
    assert "reason" in no_reason.json["details"]
    same = client.post(f"{API}/unit-check/N2/use-hr", json={"reason": "x"})
    assert same.status_code == 404
    used = client.post(f"{API}/unit-check/N1/use-hr", json={"reason": "HR decree 120/2026"})
    assert used.status_code == 200, used.json
    assert used.json["used"] == "hr" and used.json["override"]["reason"] == "HR decree 120/2026"
    again = client.post(f"{API}/unit-check/N1/use-hr", json={"reason": "again"})
    assert again.status_code == 409

    # The app now counts Andi in Payments.
    register = {
        row["org_group"]: row for row in client.get(API, query_string={"details": 1}).json["items"]
    }
    assert register["Payments"]["employees"] == 2 and register["Retail Ops"]["employees"] == 1
    summary = client.get(f"{API}/unit-check", query_string={"view": "unit"}).json["items"]
    assert {(row["org_group"], row["people"], row["using_hr"]) for row in summary} == {
        ("Payments", 2, 1),
    }
    only_hr = client.get(f"{API}/unit-check", query_string={"using_hr": "1"}).json["items"]
    assert [row["nip"] for row in only_hr] == ["N1"]

    assert client.post(f"{API}/unit-check/N3/stop-hr").status_code == 409
    # The directory catches up with Andi: the choice ends by itself.
    caught_up = [("N1", "Andi", "Bank", "Ops", "Payments"), *directory[1:]]
    assert upload(client, "directory", caught_up).status_code == 201
    override = db.session.scalar(db.select(OrgUnitOverride).filter_by(nip="N1"))
    assert override.end_reason == "caught_up" and override.ended_at is not None
    assert len(events("admin.organization.hr_unit_used")) == 1
    assert len(events("admin.organization.hr_unit_ended")) == 1


def test_stopping_the_hr_unit_goes_back_to_the_directory(client):
    sign_in(client, ALAN, roles=("administrator",))
    assert upload(client, "directory", [("N1", "Andi", *OPS)]).status_code == 201
    assert upload(client, "hr", [("N1", "Andi", "Bank", "Ops", "Payments")]).status_code == 201
    assert client.post(f"{API}/unit-check/N1/use-hr", json={"reason": "SK 1"}).status_code == 200
    stopped = client.post(f"{API}/unit-check/N1/stop-hr")
    assert stopped.status_code == 200 and stopped.json["used"] == "directory"
    assert client.get(f"{API}/sources").json["hr_choices"] == 0


def test_reading_needs_master_data_access_and_deciding_needs_manage(client):
    sign_in(client, RINA)
    assert client.get(f"{API}/sources").status_code == 403
    assert client.get(f"{API}/unit-check").status_code == 403
    assert upload(client, "directory", [("N1", "Andi", *OPS)]).status_code == 403
    assert client.post(f"{API}/unit-check/N1/use-hr", json={"reason": "x"}).status_code == 403
    sign_in(client, RINA, roles=("bcm_admin",))
    assert client.get(f"{API}/sources").status_code == 200
    assert upload(client, "directory", [("N1", "Andi", *OPS)]).status_code == 201
