"""The building profile kept on the location: emergency contacts (LRP Section B), occupants and
continuity strategy (LCP Sections C and F), recovery team and call tree."""

import pytest

from app.extensions import db
from app.models import RaLocation
from tests.conftest import RINA, sign_in
from tests.ra.ra_seed import SAMPLE, seed_ra_formula
from tests.ra.test_ra_api import create, create_location

LOCATIONS = "/api/ra/locations"


@pytest.fixture
def ra(signed_in):
    seed_ra_formula()
    return signed_in


@pytest.fixture
def location_url(ra):
    return f"{LOCATIONS}/{create_location(ra)['id']}"


@pytest.mark.parametrize("part", ["contacts", "occupants", "recovery-team", "call-tree"])
def test_requires_login(client, part):
    assert client.put(f"{LOCATIONS}/1/{part}").status_code == 401


@pytest.mark.parametrize("part", ["contacts", "occupants", "recovery-team", "call-tree"])
def test_missing_location(ra, part):
    assert ra.put(f"{LOCATIONS}/999/{part}", json={}).status_code == 404


def test_new_location_has_an_empty_profile(ra):
    location = create_location(ra)
    assert location["contacts"] == []
    assert location["occupants"] == []
    assert location["recovery_team"] == []
    assert location["call_tree"] == []
    assert location["occupant_summary"]["units"] == 0
    assert location["assessments"] == []


def test_contacts_are_replaced(ra, location_url):
    contacts = [
        {"kind": "floor_warden", "name": "Satrio Pinandito", "phone": "081905056947",
         "group_name": "SCRG", "floor": "1"},
        {"kind": "floor_warden", "name": "Wahyu Prasetyo", "phone": "0812", "group_name": "SCRG",
         "floor": "2"},
        {"kind": "hospital", "name": "RS Premier Bintaro", "phone": "(021) 27625500",
         "address": "Jl. Moh. Husni Thamrin No.1"},
    ]  # fmt: skip
    saved = ra.put(f"{location_url}/contacts", json={"contacts": contacts}).json["contacts"]
    assert [(c["kind"], c["seq"]) for c in saved] == [
        ("floor_warden", 1),
        ("floor_warden", 2),
        ("hospital", 1),
    ]
    saved = ra.put(f"{location_url}/contacts", json={"contacts": contacts[2:]}).json["contacts"]
    assert [c["name"] for c in saved] == ["RS Premier Bintaro"]
    bad = ra.put(f"{location_url}/contacts", json={"contacts": [{"kind": "pizza", "name": "x"}]})
    assert bad.status_code == 422


def test_every_contact_field_is_required(ra, location_url):
    url = f"{location_url}/contacts"
    no_phone = ra.put(url, json={"contacts": [{"kind": "police", "name": "Polsek"}]})
    assert "contacts.0.phone" in no_phone.json["details"]
    missing = ra.put(
        url,
        json={
            "contacts": [
                {"kind": "floor_warden", "name": "Satrio", "phone": "0819", "floor": "1"},
                {"kind": "police", "name": "Polsek", "phone": "110", "address": " "},
            ]
        },
    )
    assert missing.json["details"] == {
        "contacts.0.group_name": "Required.",
        "contacts.1.address": "Required.",
    }


def test_occupants_match_the_workbook_totals(ra, location_url):
    saved = ra.put(f"{location_url}/occupants", json={"occupants": SAMPLE["occupants"]}).json

    assert len(saved["occupants"]) == 39
    assert [row["seq"] for row in saved["occupants"][:3]] == [1, 2, 3]
    first = saved["occupants"][0]
    assert first["unit_name"] == "Application Access Management"
    assert (first["mtd"], first["has_bcp"], first["alternate_site"]) == ("4 hours", True, True)
    # LCP-Profil Pengguna Gedung: TOTAL =SUM(E6:E46) = 1725.
    assert saved["occupant_summary"] == {
        "units": 39,
        "employees": 1725,
        "disabled": 0,
        "pregnant": 0,
        "with_bcp": 10,
        "with_alternate_site": 11,
    }


def test_occupants_validation(ra, location_url):
    url = f"{location_url}/occupants"
    missing = ra.put(url, json={"occupants": [{"floor": "5"}]})
    assert missing.status_code == 422
    assert "occupants.0.unit_name" in missing.json["details"]

    too_many = ra.put(
        url,
        json={"occupants": [{"unit_name": "BCM", "employee_count": 5, "pregnant_count": 6}]},
    )
    assert too_many.json["details"] == {
        "occupants.0.pregnant_count": "Cannot be more than the number of employees."
    }
    negative = ra.put(url, json={"occupants": [{"unit_name": "BCM", "employee_count": -1}]})
    assert negative.status_code == 422


def test_occupants_are_replaced(ra, location_url):
    url = f"{location_url}/occupants"
    ra.put(url, json={"occupants": SAMPLE["occupants"]})
    saved = ra.put(url, json={"occupants": [{"unit_name": "BCM", "employee_count": 5}]}).json
    assert [row["unit_name"] for row in saved["occupants"]] == ["BCM"]
    assert saved["occupant_summary"]["employees"] == 5


def test_recovery_team(ra, location_url):
    url = f"{location_url}/recovery-team"
    saved = ra.put(url, json={"members": SAMPLE["recovery_team"]}).json["recovery_team"]
    assert len(saved) == 25
    assert saved[0] == {
        "seq": 1,
        "team": "location_recovery_team",
        "role": "Location Incident Commander",
        "name": "Albert Suhandinata",
        "mobile": "08111216754",
        "home_phone": None,
        # No BCM Tools user was picked as the name.
        "user_id": None,
    }
    teams = [row["team"] for row in saved]
    assert teams.count("damage_assessment_team") == 5
    assert teams.count("core_support_team") == 7

    bad = ra.put(url, json={"members": [{"team": "fire_team", "name": "x"}]})
    assert bad.status_code == 422
    assert ra.put(url, json={"members": [{"team": "core_support_team"}]}).status_code == 422
    # The role, the name and the mobile are required, as any text (the workbook's notes).
    no_name = {"team": "core_support_team", "role": "Logistics"}
    details = ra.put(url, json={"members": [no_name]}).json["details"]
    assert set(details) == {"members.0.name", "members.0.mobile"}
    security = {
        "team": "emergency_response_team", "role": "Security", "name": "(Sesuai Shift)",
        "mobile": "(Sesuai Shift)",
    }  # fmt: skip
    wardens = [
        {"team": "emergency_response_team", "role": "Floor Warden", "name": name, "mobile": phone}
        for name, phone in (("Sesuai Tab LRP (front)", "Sesuai Tab LRP (front)"), ("Budi", "0812"))
    ]
    saved = ra.put(url, json={"members": [*wardens, security]}).json["recovery_team"]
    assert [(m["role"], m["name"], m["mobile"]) for m in saved] == [
        ("Floor Warden", "Sesuai Tab LRP (front)", "Sesuai Tab LRP (front)"),
        ("Floor Warden", "Budi", "0812"),
        ("Security", "(Sesuai Shift)", "(Sesuai Shift)"),
    ]


def test_call_tree_numbers_each_level(ra, location_url):
    url = f"{location_url}/call-tree"
    saved = ra.put(url, json={"entries": SAMPLE["call_tree"]}).json["call_tree"]
    assert len(saved) == 39
    assert [(row["level"], row["seq"]) for row in saved[:2]] == [(1, 1), (1, 2)]
    level_two = [row for row in saved if row["level"] == 2]
    assert level_two[0]["seq"] == 1
    assert level_two[0]["caller"] == "LIC – LEGIRAN"
    assert ra.put(url, json={"entries": [{"level": 4, "contact_name": "x"}]}).status_code == 422
    missing = ra.put(url, json={"entries": [{"level": 1, "contact_name": "Sari"}]}).json["details"]
    assert set(missing) == {"entries.0.caller", "entries.0.mobile"}
    # One caller calls several contacts; a contact and its mobile can be notes, the division
    # can be left out.
    notes = [
        ("Floor Warden", "(Lihat Lampiran 2)", "(Lihat Lampiran 2)"),
        ("Security", "(mengikuti jadwal shift)", "Sesuai shift"),
        ("(RTF Sesuai dokumen BC Plan masing-masing Critical Business Function)", None, "-"),
    ]
    entries = [
        {"level": 3, "caller": "Legiran · ERT", "contact_name": contact, "division": division,
         "mobile": mobile}
        for contact, division, mobile in notes
    ]  # fmt: skip
    saved = ra.put(url, json={"entries": entries}).json["call_tree"]
    assert [(e["seq"], e["caller"], e["division"], e["mobile"]) for e in saved] == [
        (1, "Legiran · ERT", "(Lihat Lampiran 2)", "(Lihat Lampiran 2)"),
        (2, "Legiran · ERT", "(mengikuti jadwal shift)", "Sesuai shift"),
        (3, "Legiran · ERT", None, "-"),
    ]


def test_profile_is_shared_by_every_assessment_of_the_location(ra, location_url):
    location_id = int(location_url.rsplit("/", 1)[1])
    ra.put(f"{location_url}/occupants", json={"occupants": SAMPLE["occupants"]})
    create(ra, location_id=location_id)
    create(ra, location_id=location_id, period_year=2026, assessment_date="2026-03-02")

    detail = ra.get(location_url).json
    assert [row["period_year"] for row in detail["assessments"]] == [2026, 2025]
    assert detail["occupant_summary"]["employees"] == 1725


def test_deleting_an_unused_location_is_a_soft_delete(ra, location_url):
    """The building is kept (with its profile and ID) but hidden; its page is gone (404)."""
    ra.put(f"{location_url}/call-tree", json={"entries": SAMPLE["call_tree"]})
    assert ra.delete(location_url).status_code == 204
    row = db.session.scalars(db.select(RaLocation)).one()
    assert row.deleted_at is not None and row.call_tree
    assert ra.get(location_url).status_code == 404


def test_anyone_signed_in_can_edit_the_profile(ra, location_url):
    sign_in(ra, RINA)
    url = f"{location_url}/contacts"
    police = {"kind": "police", "name": "Polsek", "phone": "110", "address": "Jl. Bintaro"}
    assert ra.put(url, json={"contacts": [police]}).status_code == 200
