"""The disasters and incidents read from the Sites app (services/ra/sites_events.py): the pull,
its schedule, RA configuration > Past disasters and the hazard page's historical review. The
Sites app is never called: a fake urlopen answers as it does."""

import io
import json
import time
import urllib.error
from datetime import datetime, timedelta
from urllib.parse import parse_qs, urlsplit

import pytest

from app.extensions import db
from app.models import AuditEvent, RaCrisisEvent, RaSitesEvent
from app.services.ra import admin_config, sites_events
from tests.conftest import ALAN, RINA, sign_in
from tests.ra.ra_seed import seed_playbook, seed_ra_formula
from tests.ra.test_ra_crisis import declare, pinned

AT = datetime(2026, 12, 4, 3, 0)
SITES = "https://sites-api.example.co.id"
KEY = "sample-shared-key-2026"
CONFIG = "/api/admin/ra-config/sites-events"
# Griya CIMB Niaga 2 (Bintaro), a branch 2 km away, one 20 km away and one in Bandung.
GRIYA = (-6.271633, 106.719358)
NEAR = (-6.2716, 106.7375)
FAR = (-6.2088, 106.8456)
BANDUNG = (-6.9175, 107.6191)


class Answer(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def event(ref, hazard="H01", started="2026-11-20T02:00:00Z", affected=(), **fields):
    return {
        "ref_no": ref,
        "type": "disaster",
        "hazard_code": hazard,
        "hazard_name": "Flood",
        "status": "open",
        "started_at": started,
        "closed_at": None,
        "latitude": GRIYA[0],
        "longitude": GRIYA[1],
        "radius_m": 3000,
        "description": "Banjir",
        "magnitude": None,
        "affected": [{"location_id": i, "distance_km": d} for i, d in affected],
        "updated_at": "2026-11-20T03:00:00Z",
        "url": f"https://sites.example.co.id/disasters/{ref[-1]}",
        **fields,
    }


@pytest.fixture
def ra(signed_in):
    """Signed in as BCM Admin, with both workbooks' hazards (as test_ra_event's)."""
    seed_ra_formula()
    seed_ra_formula("branch")
    seed_playbook()
    sign_in(signed_in, ALAN, roles=("bcm_admin",))
    return signed_in


@pytest.fixture
def sites(app, monkeypatch):
    """The Sites app, faked: `pages` is the list of items per page; every request is kept."""
    app.config.update(SITES_URL=SITES, SITES_PULL_KEY=KEY)
    monkeypatch.setattr(sites_events, "now", lambda: AT)
    state: dict = {"pages": [[]], "requests": [], "fail": None, "next": None}

    def fake(request, timeout):
        assert 0 < timeout <= 20
        state["requests"].append(request)
        if state["fail"]:
            raise state["fail"]
        query = parse_qs(urlsplit(request.full_url).query)
        page = int(query["page"][0])
        items = state["pages"][page - 1]
        following = (
            state["next"] if state["next"] else (page + 1 if page < len(state["pages"]) else None)
        )
        return Answer(json.dumps({"items": items, "next": following}).encode())

    monkeypatch.setattr(sites_events, "urlopen", fake)
    return state


@pytest.fixture
def places(ra, sites):
    return {
        "griya": pinned(ra, "Griya CIMB Niaga 2", GRIYA),
        "near": pinned(ra, "KCP Bintaro", NEAR, kind="branch"),
        "far": pinned(ra, "Menara Sudirman", FAR),
        "bandung": pinned(ra, "KC Bandung", BANDUNG, kind="branch"),
    }


def stored(ref):
    return db.session.scalar(db.select(RaSitesEvent).filter_by(ref_no=ref))


def history(client, location_id, years="from=2026&to=2026"):
    return client.get(f"/api/ra/locations/{location_id}/past-disasters?{years}").json["sites"]


# --- the pull ----------------------------------------------------------------------------------


def test_a_full_read_pages_through_and_stores_each_event_with_its_buildings(places, sites):
    griya, near = places["griya"]["id"], places["near"]["id"]
    sites["pages"] = [
        [event("DS-2026-0001", affected=[(griya, 0), (near, 2.01), (99999, 1.5)])],
        [event("IC-2026-0002", type="incident", hazard="H02", affected=[(griya, 0.4)])],
    ]
    result = sites_events.sync()
    assert result.full and not result.errors
    assert (result.pages, result.saved, result.skipped_buildings) == (2, 2, 1)
    first = sites["requests"][0]
    assert first.full_url.startswith(f"{SITES}/api/integrations/bcmtools/events?")
    assert first.get_header("X-sites-sync-key") == KEY
    query = parse_qs(urlsplit(first.full_url).query)
    assert query["page_size"] == ["500"] and query["from_year"] == ["2016"]
    assert "updated_since" not in query
    row = stored("DS-2026-0001")
    assert {(p.location_id, float(p.distance_km)) for p in row.locations} == {
        (griya, 0.0),
        (near, 2.01),
    }
    assert row.url == "https://sites.example.co.id/disasters/1" and row.read_at == AT
    settings = admin_config.settings()
    assert settings.sites_events_read_at == AT == settings.sites_events_full_at
    assert settings.sites_events_skipped == 1 and settings.sites_events_error is None


def test_changes_since_the_last_read_upsert_delete_and_replace_the_buildings(places, sites):
    griya, near = places["griya"]["id"], places["near"]["id"]
    sites["pages"] = [[event("DS-2026-0001", affected=[(griya, 0)]), event("DS-2026-0002")]]
    sites_events.sync(at=AT - timedelta(hours=1))
    sites["pages"] = [
        [
            event(
                "DS-2026-0001",
                status="closed",
                closed_at="2026-11-25T00:00:00Z",
                affected=[(near, 2.0)],
            ),  # fmt: skip
            {"ref_no": "DS-2026-0002", "deleted": True},
        ]
    ]
    result = sites_events.sync()
    assert not result.full and (result.saved, result.deleted) == (1, 1)
    query = parse_qs(urlsplit(sites["requests"][-1].full_url).query)
    # From a little before the last good read.
    assert query["updated_since"] == ["2026-12-04T01:55:00Z"]
    row = stored("DS-2026-0001")
    assert row.status == "closed" and row.closed_at == datetime(2026, 11, 25)
    assert [p.location_id for p in row.locations] == [near]
    assert stored("DS-2026-0002") is None


def test_reading_an_event_again_keeps_its_buildings_and_updates_their_distance(places, sites):
    """The same (event, building) pair read twice is updated in place: MySQL's unique key refuses
    a replacement that inserts before it deletes."""
    griya, near = places["griya"]["id"], places["near"]["id"]
    sites["pages"] = [[event("DS-2026-0001", affected=[(griya, 0), (near, 2.0)])]]
    sites_events.sync(full=True, at=AT - timedelta(hours=1))
    first = {p.location_id: p.id for p in stored("DS-2026-0001").locations}
    sites["pages"] = [[event("DS-2026-0001", affected=[(griya, 0.5)])]]
    sites_events.sync(full=True)
    places_now = {p.location_id: p for p in stored("DS-2026-0001").locations}
    assert list(places_now) == [griya] and float(places_now[griya].distance_km) == 0.5
    assert places_now[griya].id == first[griya]


def test_a_full_read_removes_what_the_sites_app_no_longer_lists(places, sites):
    sites["pages"] = [[event("DS-2026-0001"), event("DS-2026-0002")]]
    sites_events.sync()
    sites["pages"] = [[event("DS-2026-0002")]]
    result = sites_events.sync(full=True)
    assert result.removed == 1 and stored("DS-2026-0001") is None


def test_the_address_is_never_taken_from_the_answer(places, sites):
    sites["pages"] = [[event("DS-2026-0001", url="javascript:alert(1)")], []]
    sites["next"] = "https://evil.example.com/steal"
    result = sites_events.sync()
    assert result.errors and "next page" in result.errors[0]
    assert all(r.full_url.startswith(SITES) for r in sites["requests"])
    assert len(sites["requests"]) == 1
    # Nothing of a failed read is kept.
    assert stored("DS-2026-0001") is None
    sites["next"] = None
    sites["pages"] = [[event("DS-2026-0001", url="javascript:alert(1)")]]
    sites_events.sync()
    assert stored("DS-2026-0001").url is None


def test_a_refused_key_or_an_unreachable_app_is_kept_as_the_last_error(places, sites):
    sites["fail"] = urllib.error.HTTPError(SITES, 401, "No", hdrs=None, fp=None)
    result = sites_events.sync()
    assert result.errors == ["The Sites app refused the key (HTTP 401)."]
    settings = admin_config.settings()
    assert settings.sites_events_read_at is None and settings.sites_events_tried_at == AT
    assert settings.sites_events_error == result.errors[0]
    assert KEY not in settings.sites_events_error
    sites["fail"] = urllib.error.URLError("timed out")
    assert "couldn't be read: timed out" in sites_events.sync().errors[0]
    sites["fail"] = None
    sites_events.sync()
    assert admin_config.settings().sites_events_error is None


def test_the_whole_read_has_one_time_limit(places, sites, monkeypatch, app):
    app.config["SITES_TIMEOUT_SECONDS"] = 1

    def hanging(request, timeout):
        time.sleep(timeout + 1)
        return Answer(b"{}")

    monkeypatch.setattr(sites_events, "urlopen", hanging)
    started = time.monotonic()
    result = sites_events.sync()
    assert time.monotonic() - started < 1.9
    assert result.errors == ["The Sites app couldn't be read: timed out."]


def test_an_answer_too_large_or_unreadable_is_refused(places, sites, monkeypatch):
    monkeypatch.setattr(sites_events, "MAX_BYTES", 100)
    sites["pages"] = [[event("DS-2026-0001")]]
    assert "too large" in sites_events.sync().errors[0]
    monkeypatch.setattr(sites_events, "MAX_BYTES", 8 * 1024 * 1024)
    sites["pages"] = [["not an event"]]
    assert not sites_events.sync().errors  # an unreadable event is skipped, not an error


def test_one_unreadable_event_is_skipped_and_never_stalls_the_read(places, sites):
    sites["pages"] = [[event("DS-2026-0001"), event("DS-2026-0002")]]
    sites_events.sync(full=True, at=AT - timedelta(hours=1))
    sites["pages"] = [
        [
            {"ref_no": "DS-2026-0009", "type": "storm"},
            event("DS-2026-0002", radius_m="wide"),
            event("DS-2026-0003"),
        ]
    ]
    result = sites_events.sync(full=True)
    assert not result.errors and result.skipped_events == 2 and result.saved == 1
    settings = admin_config.settings()
    assert settings.sites_events_read_at == AT and settings.sites_events_error is None
    assert stored("DS-2026-0003") is not None
    # A stored event whose new version is unreadable keeps its row; the one no longer listed goes.
    assert stored("DS-2026-0002") is not None and stored("DS-2026-0001") is None


def test_an_unexpected_error_rolls_the_session_back_and_is_kept(places, sites, monkeypatch):
    sites["pages"] = [[event("DS-2026-0001")]]

    def broken(item):
        raise OverflowError("a date out of range")

    monkeypatch.setattr(sites_events, "_event", broken)
    result = sites_events.sync(full=True)
    assert result.errors == ["The Sites app couldn't be read: OverflowError."]
    # The session still works for what runs next (the reminders).
    assert db.session.scalar(db.select(db.func.count()).select_from(RaSitesEvent)) == 0
    assert admin_config.settings().sites_events_error


def test_plain_http_is_refused_on_a_server(places, sites, app):
    app.config.update(SITES_URL="http://sites-api.example.co.id", APP_ENV="prod")
    result = sites_events.sync()
    assert "https://" in result.errors[0] and sites["requests"] == []


def test_without_the_url_or_key_nothing_is_read(app, sites):
    app.config["SITES_URL"] = ""
    assert sites_events.sync_if_due(scheduled=True) is None
    assert sites["requests"] == []


# --- the schedule ------------------------------------------------------------------------------


def test_the_scheduled_read_when_due_and_in_full_once_a_day(places, sites):
    assert sites_events.sync_if_due() is None  # SITES_EVENTS_SCHEDULED is off in tests
    first = sites_events.sync_if_due(at=AT, scheduled=True)
    assert first.full
    assert sites_events.sync_if_due(at=AT + timedelta(minutes=20), scheduled=True) is None
    second = sites_events.sync_if_due(at=AT + timedelta(minutes=30), scheduled=True)
    assert second is not None and not second.full
    daily = sites_events.sync_if_due(at=AT + timedelta(days=1), scheduled=True)
    assert daily.full
    admin_config.settings().sites_events_enabled = False
    db.session.commit()
    assert sites_events.sync_if_due(at=AT + timedelta(days=2), scheduled=True) is None


# --- RA configuration > Past disasters ---------------------------------------------------------


def test_the_settings_are_read_changed_audited_and_read_at_the_next_run(places, ra, sites):
    view = ra.get(CONFIG).json
    assert view["enabled"] and view["every_minutes"] == 30 and view["configured"]
    assert view["events"] == 0 and view["read_at"] is None
    saved = ra.put(CONFIG, json={"enabled": True, "every_minutes": 60})
    assert saved.status_code == 200 and saved.json["every_minutes"] == 60
    event = db.session.scalar(
        db.select(AuditEvent).filter_by(event="ra.sites_events_settings_updated")
    )
    assert event.detail["changed"] == {"every_minutes": {"from": 30, "to": 60}}
    assert ra.put(CONFIG, json={"enabled": True, "every_minutes": 5}).status_code == 422
    sites_events.sync()
    assert ra.post(f"{CONFIG}/read").json["tried_at"] is None
    assert admin_config.settings().sites_events_full_at is None


def test_reading_needs_ra_config_view_and_changing_ra_config_manage(places, ra):
    sign_in(ra, RINA, roles=("bcm_user",))
    assert ra.get(CONFIG).status_code == 403
    # BCM Management reads RA configuration but doesn't change it.
    sign_in(ra, RINA, roles=("bcm_management",))
    assert ra.get(CONFIG).status_code == 200
    assert ra.put(CONFIG, json={"enabled": False, "every_minutes": 30}).status_code == 403
    assert ra.post(f"{CONFIG}/read").status_code == 403
    sign_in(ra, ALAN, roles=("bcm_admin",))
    assert ra.put(CONFIG, json={"enabled": False, "every_minutes": 30}).status_code == 200


# --- the hazard page ---------------------------------------------------------------------------


def test_the_hazard_page_lists_the_events_that_affected_the_building(places, ra, sites):
    griya, far = places["griya"]["id"], places["far"]["id"]
    sites["pages"] = [
        [
            event("DS-2026-0001", affected=[(griya, 0)], started="2026-11-20T02:00:00Z"),
            event(
                "DS-2026-0002",
                affected=[(griya, 1.25)],
                started="2026-03-02T02:00:00Z",
                status="closed",
                closed_at="2026-03-05T00:00:00Z",
                magnitude=5.6,
            ),  # fmt: skip
            # Before the review years.
            event("DS-2024-0003", affected=[(griya, 0)], started="2024-05-01T00:00:00Z"),
            # Another hazard (an incident), and a flood that didn't reach Griya but is near.
            event("IC-2026-0004", type="incident", hazard="H02", affected=[(griya, 0.1)]),
            event("DS-2026-0005", affected=[(far, 0)], latitude=-6.30, longitude=106.75),
            # Far away (Bandung): not counted as context either.
            event("DS-2026-0006", latitude=BANDUNG[0], longitude=BANDUNG[1]),
        ]
    ]
    sites_events.sync()
    view = history(ra, griya)
    assert view["enabled"] and view["read_at"] and not view["failed"]
    assert view["from_year"] == 2026 == view["to_year"] and view["context_km"] == 25
    flood = view["hazards"]["H01"]
    assert [item["ref_no"] for item in flood["items"]] == ["DS-2026-0001", "DS-2026-0002"]
    assert flood["events"] == 2 and flood["disasters"] == 2 and flood["incidents"] == 0
    assert flood["rating"] == sites_events.historical_rating(2)
    assert flood["last"] == "2026-11-20T02:00:00Z"
    second = flood["items"][1]
    assert second == {
        "ref_no": "DS-2026-0002",
        "source": "sites",
        "type": "disaster",
        "status": "closed",
        "started_at": "2026-03-02T02:00:00Z",
        "closed_at": "2026-03-05T00:00:00Z",
        "distance_km": 1.25,
        "radius_km": 3.0,
        "description": "Banjir",
        "magnitude": 5.6,
        "url": "https://sites.example.co.id/disasters/2",
        "event_id": None,
    }
    # Declared within 25 km in the years: the two that affected Griya and the one near it.
    assert flood["nearby"] == {"disasters": 3, "incidents": 0}
    assert view["hazards"]["H02"]["items"][0]["type"] == "incident"
    assert view["hazards"]["H02"]["nearby"] == {"disasters": 0, "incidents": 1}
    wider = history(ra, griya, "from=2024&to=2026")["hazards"]["H01"]
    assert wider["events"] == 3


def test_a_branch_reads_its_own_events(places, ra, sites):
    near = places["near"]["id"]
    sites["pages"] = [[event("DS-2026-0001", affected=[(near, 2.0)])]]
    sites_events.sync()
    item = history(ra, near)["hazards"]["H01"]["items"][0]
    assert item["ref_no"] == "DS-2026-0001" and item["distance_km"] == 2.0
    assert history(ra, places["bandung"]["id"])["hazards"] == {}


def test_nothing_shows_while_off_or_never_read_and_a_failed_read_says_so(places, ra, sites):
    griya = places["griya"]["id"]
    assert history(ra, griya)["hazards"] == {} and history(ra, griya)["read_at"] is None
    sites["pages"] = [[event("DS-2026-0001", affected=[(griya, 0)])]]
    sites_events.sync()
    sites["fail"] = urllib.error.URLError("down")
    sites_events.sync()
    failed = history(ra, griya)
    assert failed["failed"] is True and "error" not in failed
    assert failed["hazards"]["H01"]["events"] == 1
    admin_config.settings().sites_events_enabled = False
    db.session.commit()
    assert history(ra, griya)["hazards"] == {}


def test_bcm_tools_own_events_count_once_with_the_sites_ones(places, ra, sites):
    """A disaster declared in BCM Tools counts too, unless the Sites app has its reference."""
    griya = places["griya"]["id"]
    own = declare(ra, location_id=griya, started_at="2026-06-01T00:00:00")
    other = declare(ra, location_id=griya, started_at="2026-07-01T00:00:00")
    sites["pages"] = [[event(own["ref_no"], affected=[(griya, 0)])]]
    sites_events.sync()
    flood = history(ra, griya)["hazards"]["H01"]
    refs = [(item["ref_no"], item["source"]) for item in flood["items"]]
    assert sorted(refs) == sorted([(own["ref_no"], "sites"), (other["ref_no"], "bcm_tools")])
    assert flood["events"] == 2 and flood["nearby"]["disasters"] == 2
    mine = next(item for item in flood["items"] if item["source"] == "bcm_tools")
    assert mine["event_id"] == other["id"] and mine["url"] is None


def test_each_event_carries_its_radius_in_km_and_its_description(places, ra, sites):
    """Both sources: the radius to 0.1 km and the description as stored (500 characters at most);
    a missing description is null."""
    griya = places["griya"]["id"]
    own = declare(ra, location_id=griya, started_at="2026-06-01T00:00:00", radius_m=5450)
    sites["pages"] = [
        [
            event("DS-2026-0091", affected=[(griya, 0)], radius_m=5000, description="x" * 500),
            event("DS-2026-0092", affected=[(griya, 0)], radius_m=1300, description=None),
        ]
    ]
    sites_events.sync()
    items = {item["ref_no"]: item for item in history(ra, griya)["hazards"]["H01"]["items"]}
    assert items["DS-2026-0091"]["radius_km"] == 5.0
    assert items["DS-2026-0091"]["description"] == "x" * 500
    assert (
        items["DS-2026-0092"]["radius_km"] == 1.3 and items["DS-2026-0092"]["description"] is None
    )
    mine = items[own["ref_no"]]
    assert mine["source"] == "bcm_tools" and mine["radius_km"] == 5.5
    row = db.session.scalar(db.select(RaCrisisEvent).filter_by(ref_no=own["ref_no"]))
    row.description = "y" * 800
    db.session.commit()
    items = {item["ref_no"]: item for item in history(ra, griya)["hazards"]["H01"]["items"]}
    assert items[own["ref_no"]]["description"] == "y" * 500
    row.description = None
    db.session.commit()
    items = {item["ref_no"]: item for item in history(ra, griya)["hazards"]["H01"]["items"]}
    assert items[own["ref_no"]]["description"] is None
