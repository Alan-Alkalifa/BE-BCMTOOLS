import pytest

from tests.conftest import ALAN, RINA, make_user, sign_in

GROUP = {"directorate": "Dir A", "sub_directorate": "Sub A", "org_group": "Group A"}
URL = "/api/masterdata/mtds"


@pytest.fixture
def admin(client):
    make_user(ALAN, **GROUP)
    sign_in(client, ALAN, roles=("bcm_admin",))
    return client


FIELDS = (
    "name", "code", "category", "hours", "for_it", "for_non_it", "description", "sort_order",
    "is_active",
)  # fmt: skip


def body_of(row: dict, **over) -> dict:
    return {**{key: row[key] for key in FIELDS}, **over}


def five_hours(**over):
    return {"name": "5 hours", "category": "Business Critical", "hours": 5, **over}


def test_the_master_starts_with_the_workbook_lists(admin):
    items = admin.get(URL).json["items"]
    assert [row["name"] for row in items][:4] == ["1 hour", "2 hours", "3 hours", "4 hours"]
    na = next(row for row in items if row["name"] == "NA")
    assert (na["for_it"], na["for_non_it"], na["category"]) == (False, True, None)
    assert next(row for row in items if row["code"] == "1week")["hours"] == 168


def test_bcm_admin_adds_and_changes_a_choice(admin):
    made = admin.post(URL, json=five_hours(sort_order=5))
    assert made.status_code == 201
    assert made.json["code"] == "5hours" and made.json["updated_by"] == "Alan Alkalifa"
    lookups = admin.get("/api/bianca/lookups").json
    assert {"value": "5 hours", "category": "Business Critical", "hours": 5.0} in lookups[
        "expected_mtd"
    ]
    changed = admin.put(f"{URL}/{made.json['id']}", json=five_hours(is_active=False))
    assert changed.json["is_active"] is False
    lookups = admin.get("/api/bianca/lookups").json
    assert "5 hours" not in [item["value"] for item in lookups["expected_mtd"]]


@pytest.mark.parametrize(
    ("body", "field"),
    [
        (five_hours(name="1 hour"), "name"),
        (five_hours(code="1hour"), "code"),
        (five_hours(hours=None), "hours"),
        (five_hours(category=None), "category"),
        (five_hours(for_it=False, for_non_it=False), "for_it"),
    ],
)
def test_a_choice_must_make_sense(admin, body, field):
    response = admin.post(URL, json=body)
    assert response.status_code == 422
    assert field in response.json["details"]


def test_only_holders_of_the_permissions_see_or_change_it(client):
    make_user(RINA, **GROUP)
    sign_in(client, RINA)  # BCM User
    assert client.get(URL).status_code == 403
    assert client.post(URL, json=five_hours()).status_code == 403


def test_the_bia_offers_only_active_choices_and_keeps_its_own(admin):
    fn = {"name": "Payments", "expected_mtd": "4 hours"}
    bia = admin.post("/api/bianca/assessments", json={"functions": [fn]}).json
    four = next(row for row in admin.get(URL).json["items"] if row["name"] == "4 hours")
    assert admin.put(f"{URL}/{four['id']}", json=body_of(four, is_active=False)).status_code == 200

    # The BIA that has it can still be saved...
    again = admin.put(f"/api/bianca/assessments/{bia['id']}", json={"functions": [fn]})
    assert again.status_code == 200
    # ...but a new one can't pick it, nor something that isn't in the master.
    for value in ("4 hours", "5 hours"):
        refused = admin.post(
            "/api/bianca/assessments", json={"functions": [{**fn, "expected_mtd": value}]}
        )
        assert refused.status_code == 422
    na = {"name": "X", "expected_mtd": "NA"}  # NA is for Part 2b only
    assert admin.post("/api/bianca/assessments", json={"functions": [na]}).status_code == 422
    dep = {"name": "X", "dependencies": [{"up_name": "Ops", "up_mtd": "SLA"}]}
    assert admin.post("/api/bianca/assessments", json={"functions": [dep]}).status_code == 201


def test_the_category_and_hours_follow_the_master(admin):
    eight = next(row for row in admin.get(URL).json["items"] if row["name"] == "8 hours")
    changed = admin.put(f"{URL}/{eight['id']}", json=body_of(eight, category="Business Critical"))
    assert changed.status_code == 200
    fn = {"name": "Payments", "expected_mtd": "8 hours"}
    bia = admin.post("/api/bianca/assessments", json={"functions": [fn]}).json
    assert bia["functions"][0]["category"] == "Business Critical"
