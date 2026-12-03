"""A head office building needs its Sub Directorate (Region) and Group: on a new building, a new
building with its RA, the import and any save that gives them. A branch's come from the region
directory, and the migration of signed historical workbooks is not held to it."""

from app.extensions import db
from app.models import OrganizationUnit, RaLocation
from tests.conftest import ALAN, sign_in
from tests.ra.ra_seed import ADDRESS, BRANCH_ADDRESS
from tests.ra.test_ra_api import ra  # noqa: F401  (the signed-in client fixture)
from tests.ra.test_ra_import import GRIYA, IMPORT, NEW_BUILDING, upload

LOCATIONS = "/api/ra/locations"
HEAD_OFFICE = {**BRANCH_ADDRESS, "name": "Menara Sentraya"}
MESSAGES = {"sub_directorate": "Choose the Sub Directorate.", "org_group": "Choose the group."}


def structure(*rows: tuple[str, str, str]) -> None:
    for directorate, sub_directorate, group in rows:
        db.session.add(
            OrganizationUnit(
                directorate=directorate, sub_directorate=sub_directorate, org_group=group
            )
        )
    db.session.commit()


def test_a_head_office_building_needs_its_sub_directorate_and_group(ra):  # noqa: F811
    sign_in(ra, ALAN, roles=("bcm_admin",))
    for values in ({}, {"sub_directorate": "  ", "org_group": ""}):
        refused = ra.post(LOCATIONS, json={**HEAD_OFFICE, **values})
        assert (refused.status_code, refused.json["details"]) == (422, MESSAGES)
    half = ra.post(LOCATIONS, json={**HEAD_OFFICE, "sub_directorate": "Ops Support"})
    assert half.json["details"] == {"org_group": "Choose the group."}
    assert db.session.scalar(db.select(db.func.count(RaLocation.id))) == 0
    assert ra.post(LOCATIONS, json={**ADDRESS, "name": "Menara Sentraya"}).status_code == 201


def test_a_sub_directorate_without_groups_needs_no_group(ra):  # noqa: F811
    structure(("OPS", "Digital", ""), ("OPS", "General Services", "Facilities"))
    sign_in(ra, ALAN, roles=("bcm_admin",))
    without = ra.post(LOCATIONS, json={**HEAD_OFFICE, "sub_directorate": "Digital"})
    assert without.status_code == 201, without.json
    needed = ra.post(
        LOCATIONS, json={**HEAD_OFFICE, "name": "Griya", "sub_directorate": "General Services"}
    )
    assert needed.json["details"] == {"org_group": "Choose the group."}


def test_a_save_that_gives_them_cannot_empty_them_and_another_save_still_works(ra):  # noqa: F811
    sign_in(ra, ALAN, roles=("bcm_admin",))
    building = ra.post(LOCATIONS, json={**ADDRESS, "name": "Menara Sentraya"}).json
    url = f"{LOCATIONS}/{building['id']}"
    cleared = ra.put(url, json={"sub_directorate": None, "org_group": None})
    assert (cleared.status_code, cleared.json["details"]) == (422, MESSAGES)
    # One saved before they were required: a map pin alone still saves; its next full save asks.
    row = db.session.get(RaLocation, building["id"])
    row.sub_directorate = row.org_group = None
    db.session.commit()
    assert ra.put(url, json={"latitude": -6.2, "longitude": 106.8}).status_code == 200
    full = ra.put(url, json={**BRANCH_ADDRESS, "sub_directorate": None, "org_group": None})
    assert full.json["details"] == MESSAGES


def test_a_branch_is_not_held_to_them(ra):  # noqa: F811
    sign_in(ra, ALAN, roles=("bcm_admin",))
    branch = ra.post(LOCATIONS, json={**BRANCH_ADDRESS, "kind": "branch", "name": "KCP Bogor"})
    assert branch.status_code == 201, branch.json


def test_the_import_asks_for_them_for_a_new_head_office_building(ra):  # noqa: F811
    sign_in(ra, ALAN, roles=("bcm_admin",))
    lacking = {k: v for k, v in NEW_BUILDING.items() if k not in MESSAGES}
    refused = upload(ra, GRIYA.read_bytes(), IMPORT, options={"location": lacking})
    assert refused.status_code == 422, refused.json
    assert refused.json["details"] == {f"location.{k}": v for k, v in MESSAGES.items()}
    done = upload(ra, GRIYA.read_bytes(), IMPORT, options={"location": NEW_BUILDING})
    assert done.status_code in (200, 201), done.json
    row = db.session.get(RaLocation, done.json["location"]["id"])
    assert (row.sub_directorate, row.org_group) == ("Ops Support", "Building Management")
