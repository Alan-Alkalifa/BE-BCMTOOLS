"""Media Cloud's news archive as the history of the incident hazards: the strict query (the
hazard in the headline, Indonesian, all of Indonesia), the cities found in each headline (the
514 regencies and cities and the buildings' cities), the reads since 2016 per hazard a quarter at
a time, the hazard page and Sites configuration. Media Cloud is never called: a fake answers."""

import json
import urllib.parse
from datetime import date, datetime, timedelta

import pytest

from app.extensions import db
from app.models import AuditEvent, RaMediacloudDaily, RaMediacloudHazardRead, RaMediacloudStory
from app.services.ra import admin_config, mediacloud
from tests.conftest import ALAN, RINA, sign_in
from tests.ra.ra_seed import seed_ra_formula
from tests.ra.test_ra_api import create_location

AT = datetime(2026, 11, 24, 4, 0)
KEY = "0123456789abcdef0123456789abcdef01234567"
CONFIG = "/api/admin/ra-config/mediacloud"
BEKASI = {"latitude": -6.2349, "longitude": 106.9896, "city": "Kota Bekasi"}


@pytest.fixture
def ra(signed_in, app, monkeypatch):
    monkeypatch.setitem(app.config, "MEDIACLOUD_API_KEY", KEY)
    monkeypatch.setattr(mediacloud, "now", lambda: AT)
    seed_ra_formula()
    sign_in(signed_in, ALAN, roles=("bcm_admin",))
    settings = admin_config.settings()
    # Media Cloud refuses a search without a collection, so one is picked.
    settings.mediacloud_collections = [{"id": 1, "name": "Test collection"}]
    # Two incident hazards with keywords keep the tests short.
    settings.gdelt_keywords = {
        "H01": ["banjir"],  # a disaster: never searched
        "H16": ["perampokan", "rampok"],
        "H19": ["kerusuhan", "tawuran warga"],
    }
    db.session.commit()
    return signed_in


def story(url, title, day, media="kompas.com"):
    return {"id": url[-6:], "url": url, "title": title, "publish_date": day, "media_name": media}


class Fake:
    """Answers story-list by hazard (read from the query) and date range, in pages of `size`;
    records URLs."""

    def __init__(self, stories=None, size=1000, fail=None):
        self.stories = stories or {}
        self.size = size
        self.fail = fail or {}
        self.urls = []

    def __call__(self, url):
        self.urls.append(url)
        query = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(url).query))
        code = "H16" if "perampokan" in query["q"] else "H19"
        if code in self.fail:
            raise self.fail[code]
        start, end = date.fromisoformat(query["start"]), date.fromisoformat(query["end"])
        found = [
            item
            for item in self.stories.get(code, [])
            if start <= date.fromisoformat(item["publish_date"][:10]) <= end
        ]
        page = int(query.get("pagination_token") or 0)
        chunk = found[page * self.size : (page + 1) * self.size]
        more = (page + 1) * self.size < len(found)
        return json.dumps(
            {"stories": chunk, "pagination_token": str(page + 1) if more else None}
        ).encode()


def params(url):
    return dict(urllib.parse.parse_qsl(urllib.parse.urlparse(url).query))


def test_the_query_is_strict_and_covers_all_of_indonesia():
    assert mediacloud.query(["perampokan", "tawuran warga"]) == (
        'article_title:(perampokan OR "tawuran warga") AND language:id'
    )


def test_the_cities_of_indonesia_are_found_in_headlines(app):
    places = mediacloud.regencies()
    assert len(places) > 480  # 514 regencies and cities, "Kota Bogor" and "Kabupaten Bogor" one
    assert (places["jakarta selatan"], places["kepulauan seribu"], places["bogor"]) == (
        "Jakarta Selatan",
        "Kepulauan Seribu",
        "Bogor",
    )
    match = mediacloud.city_matcher(places)
    assert match("Perampokan minimarket di Bekasi") == ["bekasi"]
    assert match("PERAMPOKAN DI KOTA BEKASI") == ["bekasi"]
    # The longest name wins, and each city once.
    assert match("Tawuran warga di Bandung Barat, Bandung Barat mencekam") == ["bandung barat"]
    assert match("Kerusuhan pecah, warga Bekasi-Bogor panik") == ["bekasi", "bogor"]
    # Everyday words count only after a place word.
    assert match("Polisi buru perampok bank di Medan") == ["medan"]
    assert match("Polda Metro Jaya tangkap komplotan rampok") == []
    assert match("Lempar batu saat tawuran di Kota Batu") == ["batu"]
    assert match("Rampok gunakan palu, warga Kabupaten Sigi resah") == ["sigi"]
    assert match("Perampokan bank, polisi kejar pelaku") == []


def test_each_incident_hazard_is_read_across_indonesia_since_2016(ra):
    building = create_location(ra, name="KC Bekasi", **BEKASI)
    fake = Fake(
        stories={
            "H16": [
                story(
                    "https://kompas.com/a/111111", "Perampokan minimarket di Bekasi", "2026-11-20"
                ),
                story(
                    "https://detik.com/b/222222",
                    "Rampok bersenjata di Bekasi dan Bogor",
                    "2016-03-02 08:00:00",
                ),
                story("https://detik.com/b/333333", "Perampokan di Kota Surabaya", "2016-03-02"),
                story("https://detik.com/b/444444", "Perampokan bank, pelaku kabur", "2016-03-02"),
            ],
            "H19": [story("https://tempo.co/c/555555", "Tawuran warga di Bekasi", "2019-05-22")],
        }
    )
    assert mediacloud.due_hazards(AT) == ["H16", "H19"]
    result = mediacloud.sync(fake, at=AT, limit=200)
    assert (result.hazards, result.errors) == (2, [])
    first = params(fake.urls[0])
    assert (first["start"], first["end"], first["platform"]) == (
        "2016-01-01",
        "2016-04-01",
        "onlinenews-mediacloud",
    )
    assert first["q"] == "article_title:(perampokan OR rampok) AND language:id"
    assert (first["page_size"], first["cs"]) == ("1000", "1")
    read = db.session.get(RaMediacloudHazardRead, "H16")
    assert (read.held_from, read.read_until, read.read_at) == (date(2016, 1, 1), AT.date(), AT)
    assert (read.stories, read.tagged) == (4, 3)  # the bank robbery names no city
    counted = {
        (row.city_key, row.day): row.count
        for row in db.session.scalars(db.select(RaMediacloudDaily).filter_by(hazard_code="H16"))
    }
    assert counted == {
        ("bekasi", date(2016, 3, 2)): 1,
        ("bogor", date(2016, 3, 2)): 1,
        ("surabaya", date(2016, 3, 2)): 1,
        ("bekasi", date(2026, 11, 20)): 1,
    }

    seen = ra.get(f"/api/ra/locations/{building['id']}/past-disasters?from=2016&to=2026").json
    news = seen["mediacloud"]
    assert (news["enabled"], news["city"]) == (True, "Bekasi")
    assert set(news["hazards"]) == {"H16", "H19"}  # incident hazards only
    robbery = news["hazards"]["H16"]
    assert (robbery["stories"], robbery["days"], robbery["last"]) == (2, 2, "2026-11-20")
    assert robbery["items"][0]["title"] == "Perampokan minimarket di Bekasi"
    assert (robbery["held_from"], robbery["read_until"]) == ("2016-01-01", "2026-11-24")
    assert news["hazards"]["H19"]["stories"] == 1

    # The next day: from the last day read, and nothing counted twice.
    fake.urls.clear()
    assert mediacloud.sync_if_due(fake, at=AT + timedelta(days=1)) is not None
    assert params(fake.urls[0])["start"] == "2026-11-24"
    assert db.session.scalar(db.select(db.func.sum(RaMediacloudDaily.count))) == 5
    assert db.session.scalar(db.select(db.func.count(RaMediacloudStory.id))) == 5


def test_the_history_comes_in_over_runs_within_the_request_budget(ra):
    stories = [
        story(f"https://kompas.com/a/{n:06d}", f"Perampokan ke-{n} di Bekasi", "2016-02-01")
        for n in range(5)
    ]
    fake = Fake(stories={"H16": stories}, size=2)
    result = mediacloud.sync(fake, at=AT, limit=2)
    # The first quarter needs three pages: it is finished, then the run stops.
    assert (result.requests, len(fake.urls)) == (3, 3)
    assert [params(url).get("pagination_token") for url in fake.urls] == [None, "1", "2"]
    read = db.session.get(RaMediacloudHazardRead, "H16")
    assert (read.read_until, read.read_at) == (date(2016, 4, 1), None)
    assert mediacloud.due_hazards(AT) == ["H19", "H16"]  # never read first
    status = ra.get(CONFIG).json["history"]
    assert (status["complete"], status["due"], status["read_until"]) == (0, 2, "2016-04-01")
    # Reading the quarter again counts nothing twice.
    db.session.get(RaMediacloudHazardRead, "H16").read_until = None
    db.session.commit()
    mediacloud.sync(fake, at=AT, limit=1)
    assert db.session.scalar(db.select(db.func.sum(RaMediacloudDaily.count))) == 5


def test_a_hazard_set_as_a_disaster_is_not_searched(ra):
    ra.put("/api/admin/sites-config/hazard-types", json={"types": {"H19": "disaster"}})
    assert mediacloud.due_hazards(AT) == ["H16"]


def test_a_refused_key_stops_the_run_and_failures_wait(ra, app):
    fake = Fake(fail={"H16": RuntimeError("Media Cloud refused the key (HTTP 403).")})
    result = mediacloud.sync(fake, at=AT)
    assert result.hazards == 0 and len(result.errors) == 1 and len(fake.urls) == 1
    assert "refused the key" in admin_config.settings().mediacloud_history_error
    assert db.session.get(RaMediacloudHazardRead, "H16").error
    assert mediacloud.due_hazards(AT + timedelta(hours=1)) == ["H19"]
    # Off without a key, and off in tests unless a feeder is given.
    app.config["MEDIACLOUD_API_KEY"] = ""
    assert mediacloud.sync_if_due(Fake(), at=AT) is None
    assert ra.get(CONFIG).json["configured"] is False


def test_bcm_sets_media_cloud(ra):
    create_location(ra, name="KC Bekasi", **BEKASI)
    mediacloud.sync(Fake(), at=AT, limit=200)
    status = ra.get(CONFIG).json
    assert (status["enabled"], status["history_start"], status["hazards"]) == (
        True,
        "2016-01-01",
        ["H16", "H19"],
    )
    assert status["example_query"] == "article_title:(perampokan OR rampok) AND language:id"
    history = status["history"]
    assert (history["hazards"], history["complete"], history["due"]) == (2, 2, 0)
    assert history["cities"] > 480
    national = {"id": 34412118, "name": "Indonesia - National"}
    saved = ra.put(CONFIG, json={"enabled": True, "every_days": 7, "collections": [national]}).json
    assert (saved["every_days"], saved["collections"]) == (7, [national])
    # New collections: every hazard is read again.
    assert (saved["history"]["complete"], saved["history"]["due"]) == (0, 2)
    fake = Fake()
    mediacloud.sync(fake, at=AT)
    assert params(fake.urls[0])["cs"] == "34412118"
    event = db.session.scalars(
        db.select(AuditEvent).filter_by(event="ra.mediacloud_settings_updated")
    ).one()
    assert set(event.detail["changed"]) == {"every_days", "collections"}
    assert (
        ra.put(
            CONFIG, json={"enabled": True, "every_days": 1, "collections": [{"id": -1}]}
        ).status_code
        == 422
    )
    # New keywords for a hazard (GDELT's card) read its history again.
    db.session.add(
        RaMediacloudDaily(city_key="bekasi", hazard_code="H19", day=date(2020, 1, 1), count=1)
    )
    db.session.commit()
    gdelt_body = {
        "enabled": True,
        "incident_radius_km": 2,
        "every_days": 1,
        "themes": {},
        "keywords": {"H16": ["perampokan", "rampok"], "H19": ["tawuran"]},
    }
    assert ra.put("/api/admin/ra-config/gdelt", json=gdelt_body).status_code == 200
    assert (
        db.session.scalar(
            db.select(db.func.count()).select_from(RaMediacloudDaily).filter_by(hazard_code="H19")
        )
        == 0
    )
    assert db.session.get(RaMediacloudHazardRead, "H19") is None
    sign_in(ra, RINA, roles=("bcm_user",))
    assert (
        ra.put(CONFIG, json={"enabled": False, "every_days": 1, "collections": []}).status_code
        == 403
    )


def test_collections_are_found_by_name_in_media_clouds_directory(ra, monkeypatch):
    answer = {
        "count": 3,
        "results": [
            {
                "id": 34412118,
                "name": "Indonesia - National",
                "source_count": 120,
                "platform": "online_news",
            },
            {"id": 38376341, "name": "Indonesia - State & Local", "source_count": 310},
            {"name": "no id"},
        ],
    }
    urls = []

    def fake(url):
        urls.append(url)
        return json.dumps(answer).encode()

    found = mediacloud.search_collections("Indonesia", fake)
    assert [(item["id"], item["name"], item["sources"]) for item in found] == [
        (34412118, "Indonesia - National", 120),
        (38376341, "Indonesia - State & Local", 310),
    ]
    query = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(urls[0]).query))
    assert urls[0].split("?")[0].endswith("/sources/collections/")
    assert (query["name"], query["platform"]) == ("Indonesia", "online_news")
    assert mediacloud.search_collections("I", fake) == [] and len(urls) == 1

    monkeypatch.setattr(mediacloud, "search_collections", lambda term: found)
    listed = ra.get(f"{CONFIG}/collections?q=Indonesia").json["items"]
    assert [item["name"] for item in listed] == [
        "Indonesia - National",
        "Indonesia - State & Local",
    ]

    def down(term):
        raise RuntimeError("HTTP 503 from Media Cloud.")

    monkeypatch.setattr(mediacloud, "search_collections", down)
    assert ra.get(f"{CONFIG}/collections?q=Indonesia").status_code == 502


def test_without_a_collection_nothing_is_requested_and_one_line_says_so(ra, app):
    settings = admin_config.settings()
    settings.mediacloud_collections = None
    db.session.commit()
    fake = Fake()
    result = mediacloud.sync(fake, at=AT)
    assert fake.urls == [] and result.requests == 0
    assert result.errors == ["Pick at least one collection."]
    assert mediacloud.sync_if_due(fake, at=AT) is None and fake.urls == []
    status = ra.get(CONFIG).json
    assert (status["configured"], status["note"]) == (True, "Pick at least one collection.")
    # The directory search needs only the key.
    assert mediacloud.has_key() and not mediacloud.configured()


def test_saving_with_the_source_on_and_no_collection_is_refused(ra):
    response = ra.put(CONFIG, json={"enabled": True, "every_days": 7, "collections": []})
    assert response.status_code == 422
    assert response.json["details"]["collections"] == "Pick at least one collection."
    assert (
        ra.put(CONFIG, json={"enabled": False, "every_days": 7, "collections": []}).status_code
        == 200
    )


def _http_error(code, body, headers=None):
    import io
    import urllib.error
    from email.message import Message

    message = Message()
    for key, value in (headers or {}).items():
        message[key] = value
    return urllib.error.HTTPError("https://x", code, "x", message, io.BytesIO(body))


def _read_through_http(monkeypatch, error):
    import urllib.request

    def refuse(request, timeout=0):
        raise error

    monkeypatch.setattr(urllib.request, "urlopen", refuse)
    monkeypatch.setattr(mediacloud.time, "sleep", lambda seconds: None)
    return mediacloud.http_feeder()


def test_the_reason_media_cloud_gives_is_kept_in_the_error(ra, monkeypatch):
    note = "Must have at least one of 'ss' or 'cs' parameters"
    body = json.dumps({"note": note}).encode()
    feeder = _read_through_http(monkeypatch, _http_error(422, body))
    result = mediacloud.sync(feeder, at=AT)
    assert f"HTTP 422 from Media Cloud: {note}" in result.errors[0]
    assert note in admin_config.settings().mediacloud_history_error
    # Not JSON: the first 200 characters, as plain text, and never the key.
    feeder = _read_through_http(monkeypatch, _http_error(500, (KEY + " x" * 300).encode()))
    reason = mediacloud._reason(_http_error(500, (KEY + " x" * 300).encode()))
    assert KEY not in reason and len(reason) <= 200
    assert feeder is not None


def test_requests_are_spaced_by_six_seconds():
    assert mediacloud.PAUSE_SECONDS == 6


def test_a_429_stops_the_run_and_the_next_run_waits(ra, monkeypatch):
    feeder = _read_through_http(monkeypatch, _http_error(429, b"slow down"))
    result = mediacloud.sync(feeder, at=AT)
    assert len(result.errors) == 1 and "HTTP 429 from Media Cloud: slow down" in result.errors[0]
    assert admin_config.settings().mediacloud_wait_until == AT + timedelta(minutes=15)
    fake = Fake()
    assert mediacloud.sync_if_due(fake, at=AT + timedelta(minutes=14)) is None
    again = mediacloud.sync(fake, at=AT + timedelta(minutes=14))
    assert fake.urls == [] and "asked to wait" in again.errors[0]
    mediacloud.sync(fake, at=AT + timedelta(minutes=16))
    assert fake.urls
    # Retry-After longer than 15 minutes wins.
    feeder = _read_through_http(monkeypatch, _http_error(429, b"", {"Retry-After": "3600"}))
    later = AT + timedelta(hours=1)
    mediacloud.sync(feeder, at=later)
    assert admin_config.settings().mediacloud_wait_until == later + timedelta(hours=1)


def test_the_scheduler_reads_media_cloud_on_its_own(ra, app, monkeypatch):
    """`flask ra sync-mediacloud --if-due` is the scheduler's read (every 10 minutes); the
    30-minute `flask ra run-reminders` no longer reads Media Cloud."""
    fake = Fake()
    monkeypatch.setattr(mediacloud, "http_feeder", lambda *args, **kwargs: fake)
    runner = app.test_cli_runner()
    # Off in tests (MEDIACLOUD_SCHEDULED): silent, nothing sent.
    result = runner.invoke(args=["ra", "sync-mediacloud", "--if-due"])
    assert result.exit_code == 0 and result.output == "" and fake.urls == []
    monkeypatch.setitem(app.config, "MEDIACLOUD_SCHEDULED", True)
    # A batch big enough to read every quarter since 2016 in one run, so nothing is left due.
    monkeypatch.setitem(app.config, "MEDIACLOUD_BATCH", 500)
    runner.invoke(args=["ra", "run-reminders", "--ignore-window"])
    assert fake.urls == []
    result = runner.invoke(args=["ra", "sync-mediacloud", "--if-due"])
    assert result.exit_code == 0 and "incident hazards from Media Cloud" in result.output
    assert fake.urls
    # Nothing due right after: silent again.
    fake.urls.clear()
    result = runner.invoke(args=["ra", "sync-mediacloud", "--if-due"])
    assert result.exit_code == 0 and result.output == "" and fake.urls == []
