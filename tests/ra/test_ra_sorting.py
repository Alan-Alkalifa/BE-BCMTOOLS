"""RA tables sort by any column on the server, as SCCA's (`?sort=<column>&dir=asc|desc`)."""

import pytest

from tests.ra.ra_seed import seed_ra_formula
from tests.ra.test_ra_api import ASSESSMENTS, create, create_location


@pytest.fixture
def ra(signed_in):
    seed_ra_formula()
    seed_ra_formula("branch")
    return signed_in


def two_drafts(client):
    zeta = create(client, location_id=create_location(client, name="Zeta Tower")["id"])
    alpha = create(client, location_id=create_location(client, name="Alpha House")["id"])
    return zeta, alpha


def names(response) -> list[str]:
    assert response.status_code == 200, response.json
    return [row["location"]["name"] for row in response.json["items"]]


def test_manage_sorts_by_the_building_both_ways(ra):
    two_drafts(ra)
    url = f"{ASSESSMENTS}?mine=1&kind=head_office&sort=location"
    assert names(ra.get(f"{url}&dir=asc")) == ["Alpha House", "Zeta Tower"]
    assert names(ra.get(f"{url}&dir=desc")) == ["Zeta Tower", "Alpha House"]


def test_manage_sorts_and_pages_together(ra):
    two_drafts(ra)
    response = ra.get(f"{ASSESSMENTS}?mine=1&kind=head_office&sort=location&per_page=1&page=2")
    assert names(response) == ["Zeta Tower"]
    assert (response.json["total"], response.json["pages"]) == (2, 2)


def test_manage_keeps_the_newest_first_for_an_unknown_column(ra):
    two_drafts(ra)
    assert names(ra.get(f"{ASSESSMENTS}?mine=1&kind=head_office&sort=nope")) == [
        "Alpha House",
        "Zeta Tower",
    ]


def test_monitoring_list_sorts_by_the_building(ra):
    two_drafts(ra)
    url = "/api/ra/monitoring/register?kind=head_office&sort=location"
    assert names(ra.get(f"{url}&dir=asc")) == ["Alpha House", "Zeta Tower"]
    assert names(ra.get(f"{url}&dir=desc")) == ["Zeta Tower", "Alpha House"]


def test_empty_values_come_last_whichever_way(ra):
    two_drafts(ra)
    url = "/api/ra/monitoring/register?kind=head_office&sort=approved"
    for direction in ("asc", "desc"):
        rows = ra.get(f"{url}&dir={direction}").json["items"]
        refs = [row["approved"] for row in rows]
        assert refs == sorted(refs, key=lambda ref: ref is None)
