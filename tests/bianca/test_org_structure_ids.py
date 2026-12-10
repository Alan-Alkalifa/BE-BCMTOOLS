"""Organization structure, 10 Dec 2026: units know their parent (D98) and the audit's small
fixes (B1, B2, B3, B5, F5; docs/dev-plan/specs/2026-12-10-struktur-organisasi-fase-0-1.md)."""

import io
from datetime import date
from types import SimpleNamespace

from openpyxl import load_workbook

from app.extensions import db
from app.models import OrganizationUnit
from app.services.bianca import org_changes, organization
from tests.conftest import ALAN, RINA, make_user, sign_in

API = "/api/masterdata/organization"


def path(directorate="", sub_directorate="", org_group=""):
    return {
        "directorate": directorate,
        "sub_directorate": sub_directorate,
        "org_group": org_group,
    }


def unit(*names) -> OrganizationUnit:
    row = organization.unit_at((*names, *("",) * (3 - len(names))))
    assert row is not None, names
    return row


def add(client, *names):
    response = client.post(API, json=path(*names))
    assert response.status_code == 201, response.json


def test_a_new_unit_points_at_its_parent_and_the_register_says_so(client):
    sign_in(client, ALAN, roles=("administrator",))
    for names in (("Bank",), ("Bank", "Ops"), ("Bank", "Ops", "Net")):
        add(client, *names)
    assert unit("Bank").parent_id is None
    assert unit("Bank", "Ops").parent_id == unit("Bank").id
    assert unit("Bank", "Ops", "Net").parent_id == unit("Bank", "Ops").id
    rows = client.get(API, query_string={"details": 1}).json["items"]
    net = next(row for row in rows if row["org_group"] == "Net")
    assert net["parent_id"] == unit("Bank", "Ops").id


def test_a_moved_unit_takes_its_new_parent_and_keeps_its_children(client):
    sign_in(client, ALAN, roles=("administrator",))
    for names in (("Bank",), ("Bank", "Ops"), ("Bank", "Ops", "Net"), ("Retail",)):
        add(client, *names)
    ops, net = unit("Bank", "Ops"), unit("Bank", "Ops", "Net")
    moved = client.post(
        f"{API}/changes", json={"previous": path("Bank", "Ops"), "current": path("Retail", "Ops")}
    )
    assert moved.status_code == 201, moved.json
    assert ops.parent_id == unit("Retail").id
    assert net.parent_id == ops.id and organization.path_of(net) == ("Retail", "Ops", "Net")


def test_a_move_onto_an_empty_unit_hands_its_children_to_the_unit_that_moved_in(client):
    sign_in(client, ALAN, roles=("administrator",))
    for names in (
        ("Bank",),
        ("Bank", "Ops"),
        ("Retail",),
        ("Retail", "Ops"),
        ("Retail", "Ops", "Card"),
    ):
        add(client, *names)
    ops, card = unit("Bank", "Ops"), unit("Retail", "Ops", "Card")
    org_changes.record(("Bank", "Ops", ""), ("Retail", "Ops", ""))
    db.session.commit()
    assert unit("Retail", "Ops").id == ops.id
    assert card.parent_id == ops.id


def test_reopening_a_unit_in_the_edit_form_is_a_change_and_needs_an_open_parent(client):
    sign_in(client, ALAN, roles=("administrator",))
    for names in (("Bank",), ("Bank", "Ops")):
        add(client, *names)
    ops = path("Bank", "Ops")
    closed = client.put(API, json={"path": ops, "unit": {**ops, "is_active": False}})
    assert closed.status_code == 200, closed.json
    bank = path("Bank")
    assert (
        client.put(API, json={"path": bank, "unit": {**bank, "is_active": False}}).status_code
        == 200
    )
    blocked = client.put(API, json={"path": ops, "unit": {**ops, "is_active": True}})
    assert blocked.status_code == 422
    assert blocked.json["details"] == {"organization": "Reopen the parent unit first."}

    assert (
        client.put(API, json={"path": bank, "unit": {**bank, "is_active": True}}).status_code == 200
    )
    reopened = client.put(API, json={"path": ops, "unit": {**ops, "is_active": True}})
    assert reopened.status_code == 200, reopened.json
    assert reopened.json["available"] is True
    kinds = [
        (row["kind"], row["current"]["sub_directorate"])
        for row in client.get(f"{API}/changes").json["items"]
    ]
    # Made once, reopened once: both in the history.
    assert kinds.count(("new", "Ops")) == 2


def test_a_code_is_unique_in_the_whole_structure_once_it_changes(client):
    sign_in(client, ALAN, roles=("administrator",))
    for names in (("Bank",), ("Bank", "Ops"), ("Retail",), ("Retail", "Cards")):
        add(client, *names)
    ops, cards = path("Bank", "Ops"), path("Retail", "Cards")
    assert client.put(API, json={"path": ops, "unit": {**ops, "code": "G01"}}).status_code == 200
    taken = client.put(API, json={"path": cards, "unit": {**cards, "code": "g01"}})
    assert taken.status_code == 422
    assert taken.json["details"] == {"code": "Another unit already uses this code."}
    # A duplicate from before the rule stays until someone changes the code.
    unit("Retail", "Cards").code = "G01"
    db.session.commit()
    kept = client.put(
        API, json={"path": cards, "unit": {**cards, "code": "G01", "description": "x"}}
    )
    assert kept.status_code == 200, kept.json


def test_the_exports_name_the_source_and_status_as_they_are(client):
    sign_in(client, ALAN, roles=("administrator",))
    for names in (("Bank",), ("Bank", "Ops")):
        add(client, *names)
    unit("Bank", "Ops").origin = "ldap"
    org_changes.record(None, ("Retail", "", ""), source="ldap_import", origin="ldap")
    db.session.commit()
    bank = path("Bank")
    assert (
        client.put(API, json={"path": bank, "unit": {**bank, "is_active": False}}).status_code
        == 200
    )

    sheet = load_workbook(io.BytesIO(client.get(f"{API}/export.xlsx").data))["Sub Directorate"]
    header = [cell.value for cell in sheet[1]]
    assert header[-3:] == ["Source", "Is active", "Available"]
    # Closing Bank closed Ops too: inactive and not available.
    assert [cell.value for cell in sheet[2]][-3:] == ["Directory", False, False]

    history = load_workbook(io.BytesIO(client.get(f"{API}/changes/export.xlsx").data)).active
    sources = [row[11].value for row in history.iter_rows(min_row=6)]
    assert "Directory import" in sources and "Manual" in sources


def test_history_times_are_utc_and_the_default_date_is_today_in_jakarta(client, monkeypatch):
    sign_in(client, ALAN, roles=("administrator",))
    monkeypatch.setattr(org_changes, "local_today", lambda: date(2026, 12, 11))
    made = client.post(f"{API}/changes", json={"current": path("Bank")})
    assert made.status_code == 201, made.json
    assert made.json["effective_date"] == "2026-12-11"
    assert made.json["recorded_at"].endswith("Z")


def test_the_bia_email_goes_only_to_the_owner_of_an_active_unit_it_can_tell_apart(client):
    owner = make_user(RINA)
    sign_in(client, ALAN, roles=("administrator",))
    for names in (("Bank",), ("Bank", "Ops"), ("Bank", "Ops", "Net")):
        add(client, *names)
    net = unit("Bank", "Ops", "Net")
    net.owner_id = owner.id
    db.session.commit()
    exact = SimpleNamespace(directorate="Bank", sub_directorate="Ops", org_group="Net")
    elsewhere = SimpleNamespace(directorate="Retail", sub_directorate="Cards", org_group="Net")
    assert organization.assigned_owner(exact) == owner
    # The only active Group named Net: a BIA naming another path still finds it.
    assert organization.assigned_owner(elsewhere) == owner

    for names in (("Retail",), ("Retail", "Cards"), ("Retail", "Cards", "Net")):
        add(client, *names)
    assert organization.assigned_owner(exact) == owner
    # Two Groups named Net: the name alone no longer says which owner.
    other = SimpleNamespace(directorate="Retail", sub_directorate="Loans", org_group="Net")
    assert organization.assigned_owner(other) is None

    net.is_active = False
    db.session.commit()
    assert organization.assigned_owner(exact) is None
