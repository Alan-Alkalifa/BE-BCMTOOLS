"""GDELT's disaster news: the map's places from the GKG GeoJSON API, the hazard page's history
from the DOC 2.0 API (kept per city and hazard), and Sites configuration. GDELT is never called:
a fake answers each URL as GDELT does."""

import json
import urllib.parse
from datetime import date, datetime, timedelta

import pytest

from app.extensions import db
from app.models import AuditEvent, RaGdeltDaily, RaGdeltPoint, RaGdeltRead, RaHazardType
from app.services.ra import admin_config, gdelt
from tests.conftest import ALAN, RINA, sign_in
from tests.ra.ra_seed import seed_ra_formula
from tests.ra.test_ra_api import create_location

AT = datetime(2026, 11, 23, 4, 0)
CONFIG = "/api/admin/sites-config/gdelt"
# Sudirman, Jakarta Selatan, and a branch in Bandung.
SUDIRMAN = {"latitude": -6.2088, "longitude": 106.8215}
BANDUNG = {"latitude": -6.9175, "longitude": 107.6191, "city": "Kota Bandung"}


# The map has incident news only. These tests read the natural hazards' themes too (floods,
# earthquakes), so they are set as incidents here, with a 10 km radius.
NATURAL = ("H01", "H02", "H03", "H04", "H05", "H08", "H09")


@pytest.fixture(autouse=True)
def _clock(monkeypatch):
    """GDELT's clock reads AT: the map keeps 7 days of news counted back from now(), so with the
    real clock these tests began to fail a week after AT."""
    monkeypatch.setattr(gdelt, "now", lambda: AT)


@pytest.fixture
def ra(signed_in):
    seed_ra_formula()
    sign_in(signed_in, ALAN, roles=("bcm_admin",))
    for code in NATURAL:
        db.session.add(RaHazardType(hazard_code=code, type="incident"))
    admin_config.settings().gdelt_incident_radius_km = 10
    db.session.commit()
    return signed_in


def feature(lon, lat, url, name="Jakarta, Jakarta Raya, Indonesia", geores=3, published=None):
    return {
        "type": "Feature",
        "geometry": {"type": "Point", "coordinates": [lon, lat]},
        "properties": {
            "name": name,
            "geores": geores,
            "url": url,
            "domain": urllib.parse.urlparse(url).netloc,
            "urllangcode": "ind",
            "urltone": -4.25,
            "urlpubtimedate": published or "2026-11-23T03:15:00Z",
        },
    }


FLOODS = {
    "type": "FeatureCollection",
    "features": [
        # Jakarta, twice (two articles), within 10 km of Sudirman.
        feature(106.8456, -6.2146, "https://news.example.id/banjir-jakarta"),
        feature(106.8456, -6.2146, "https://kabar.example.id/genangan"),
        # Indonesia's centre (country level) and a city outside Indonesia: left out.
        feature(120.0, -5.0, "https://news.example.id/indonesia", name="Indonesia", geores=1),
        feature(100.5, 13.75, "https://news.example.th/bangkok", name="Bangkok, Thailand"),
        # Medan: no building near.
        feature(98.6722, 3.5952, "https://news.example.id/medan", name="Medan, Sumatera Utara"),
    ],
}


def timeline(days: dict[str, int]) -> dict:
    return {
        "query_details": {"title": "x"},
        "timeline": [
            {
                "series": "Article Count",
                "data": [
                    {"date": f"{day}T000000Z", "value": n, "norm": 9999} for day, n in days.items()
                ],
            }
        ],
    }


def articles(*items) -> dict:
    return {
        "articles": [
            {
                "url": url,
                "title": title,
                "seendate": seen,
                "domain": urllib.parse.urlparse(url).netloc,
                "language": "Indonesian",
                "sourcecountry": "Indonesia",
            }
            for url, title, seen in items
        ]
    }


class Fake:
    """Answers GDELT's URLs: GKG by theme, DOC by mode and city. Records each URL."""

    def __init__(self, gkg=None, doc=None):
        self.gkg = gkg or {}
        self.doc = doc or {}
        self.urls = []

    def __call__(self, url):
        self.urls.append(url)
        query = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(url).query))
        if "gkg_geojson" in url:
            theme = query["QUERY"].split(",")[0]
            answer = self.gkg.get(theme, {"type": "FeatureCollection", "features": []})
        else:
            city = query["query"].split('"')[-2]
            answer = self.doc.get((query["mode"], city), {})
        if isinstance(answer, Exception):
            raise answer
        return answer if isinstance(answer, bytes) else json.dumps(answer).encode()


def test_the_city_is_written_as_news_writes_it():
    assert gdelt.city_name("Kota Adm. Jakarta Selatan") == "Jakarta Selatan"
    assert gdelt.city_name("KOTA ADMINISTRASI JAKARTA UTARA") == "JAKARTA UTARA"
    assert gdelt.city_name("Kabupaten Bogor") == "Bogor"
    assert gdelt.city_name("Kab. Bandung Barat") == "Bandung Barat"
    assert gdelt.city_name("Kota Bandung") == "Bandung"
    assert gdelt.city_key("Jakarta Selatan") == "jakarta selatan"
    assert gdelt.city_name(None) is None and gdelt.city_name("  ") is None


def test_the_queries_follow_gdelts_syntax(app):
    with app.app_context():
        url = gdelt.doc_url("artlist", ["banjir", "banjir bandang"], "Jakarta Selatan", "1y")
        query = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(url).query))
        assert query["query"] == '(banjir OR "banjir bandang") "Jakarta Selatan" sourcecountry:ID'
        assert (query["mode"], query["maxrecords"], query["sort"]) == ("artlist", "10", "datedesc")
        single = gdelt.doc_url("timelinevolraw", ["tsunami"], "Bandung", "8d")
        assert "query=tsunami+%22Bandung%22" in single
        gkg = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(gdelt.gkg_url("TERROR", 90)).query))
        assert (gkg["QUERY"], gkg["TIMESPAN"], gkg["OUTPUTTYPE"]) == (
            "TERROR,geoname:Indonesia",
            "90",
            "1",
        )
        assert gdelt.gkg_url("TERROR", 5000).count("TIMESPAN=1440") == 1


TITLES = {
    "https://kabar.example.id/genangan": "Genangan dan banjir di Jakarta Timur",
    "https://news.example.id/medan": "Harga cabai naik di Medan",
}


class Titles:
    """Answers each article's title as its page would; records the pages read."""

    def __init__(self, titles=None):
        self.titles = TITLES if titles is None else titles
        self.read = []

    def __call__(self, url):
        self.read.append(url)
        return self.titles.get(url)


def test_the_map_keeps_city_level_places_in_indonesia(ra, app, monkeypatch):
    monkeypatch.setitem(app.config, "GDELT_TITLE_BATCH", 10)
    sudirman = create_location(ra, name="Menara Sudirman", **SUDIRMAN)
    fake = Fake(gkg={"NATURAL_DISASTER_FLOODS": FLOODS})
    titles = Titles()
    result = gdelt.poll(fake, at=AT, reader=titles)
    assert (result.read, result.kept, result.errors) == (3, 3, [])
    # The flood is in the first address (banjir-jakarta): no page read. The other two pages
    # are read; Medan's title is about chilli prices, so the theme came from the body.
    assert sorted(titles.read) == sorted(TITLES)
    assert (result.titles.kept, result.titles.dropped, result.titles.waiting) == (2, 1, 0)
    # One request per theme of every hazard, over the last 24 hours the first time.
    assert result.themes == sum(len(t) for t in gdelt.DEFAULT_THEMES.values())
    assert all("TIMESPAN=1440" in url for url in fake.urls)
    assert admin_config.settings().gdelt_polled_at == AT

    # Read again an hour later: over the time since (plus a margin), nothing kept twice.
    fake.urls.clear()
    again = gdelt.poll(fake, at=AT + timedelta(hours=1), reader=titles)
    assert again.kept == 0 and all("TIMESPAN=90" in url for url in fake.urls)
    assert db.session.scalar(db.select(db.func.count(RaGdeltPoint.id))) == 3

    report = ra.get("/api/ra/gdelt").json
    # Medan is left out: only places whose article's title names the hazard show.
    assert (report["matching"], report["affected"], report["days"]) == (1, 1, 7)
    jakarta = report["items"][0]
    assert (jakarta["articles_count"], jakarta["hazards"]) == (2, ["H01"])
    assert jakarta["places"][0]["id"] == sudirman["id"] and jakarta["places"][0]["distance_km"] < 3
    assert jakarta["articles"][0]["domain"].endswith("example.id")
    assert {article["title"] for article in jakarta["articles"]} == {
        None,  # kept by its address: the page wasn't read
        "Genangan dan banjir di Jakarta Timur",
    }
    assert report["source"] == "The GDELT Project"
    assert ra.get("/api/ra/gdelt?hazard=H03").json["items"] == []
    assert ra.get("/api/ra/gdelt?days=x").status_code == 422

    # Kept 7 days.
    gdelt.poll(Fake(), at=AT + timedelta(days=8))
    assert db.session.scalar(db.select(db.func.count(RaGdeltPoint.id))) == 0

    sign_in(ra, RINA, roles=("bcm_user",))
    assert ra.get("/api/ra/gdelt").status_code == 200


def test_a_title_names_the_hazard_as_whole_words():
    words = ["banjir", "banjir bandang", "flood"]
    assert gdelt.names_hazard("Banjir Bandang Terjang Garut", words)
    assert gdelt.names_hazard(
        gdelt.address_words("https://x.id/read/2026/11/23/banjir-rendam-bekasi.html"), words
    )
    assert gdelt.names_hazard("Floods hit Medan", ["floods"]) and not gdelt.names_hazard(
        "Floods hit Medan", ["flood"]
    )
    assert not gdelt.names_hazard("Banjirnya promo akhir tahun", words)
    assert not gdelt.names_hazard(None, words)


def test_a_place_shows_only_when_the_headline_names_it_too(ra, app, monkeypatch):
    """GDELT puts a point on every place an article mentions. "Banjir rendam Bekasi" keeps
    Bekasi; the Jakarta it names in its body is left out."""
    monkeypatch.setitem(app.config, "GDELT_TITLE_BATCH", 10)
    url = "https://news.example.id/read/2026/11/23/123456"
    bekasi_flood = {
        "type": "FeatureCollection",
        "features": [
            feature(106.9896, -6.2349, url, name="Bekasi, Jawa Barat, Indonesia"),
            feature(106.8456, -6.2146, url, name="Jakarta, Jakarta Raya, Indonesia"),
            # Its address names the flood and the place: no page read.
            feature(
                106.79,
                -6.59,
                "https://x.example.id/banjir-bogor",
                name="Bogor, Jawa Barat, Indonesia",
            ),
            # The headline names the place but not the hazard.
            feature(
                107.6191, -6.9175, "https://x.example.id/9", name="Bandung, Jawa Barat, Indonesia"
            ),
        ],
    }
    titles = Titles(
        {
            url: "Banjir Rendam Bekasi, Ribuan Warga Mengungsi",
            "https://x.example.id/9": "Harga beras naik di Bandung",
        }
    )
    result = gdelt.poll(Fake(gkg={"NATURAL_DISASTER_FLOODS": bekasi_flood}), at=AT, reader=titles)
    assert sorted(titles.read) == sorted([url, "https://x.example.id/9"])
    kept = {
        row.name.split(",")[0]: row.title_ok
        for row in db.session.scalars(
            db.select(RaGdeltPoint).where(RaGdeltPoint.hazard_code == "H01")
        )
    }
    assert kept == {"Bekasi": True, "Jakarta": False, "Bogor": True, "Bandung": False}
    assert (result.titles.kept, result.titles.dropped) == (2, 1)
    names = {item["name"] for item in ra.get("/api/ra/gdelt").json["items"]}
    assert names == {"Bekasi, Jawa Barat, Indonesia", "Bogor, Jawa Barat, Indonesia"}
    assert gdelt.place_word("Kota Bekasi, Jawa Barat, Indonesia") == "Bekasi"


def test_the_page_title_is_read_from_its_head():
    page = (
        b"<html><head><title>Kompas.com - Berita</title>"
        b'<meta content="Gempa M5,2 guncang Cianjur &amp; Sukabumi" property="og:title">'
        b"</head></html>"
    )
    assert gdelt.page_title(page) == "Gempa M5,2 guncang Cianjur & Sukabumi"
    assert gdelt.page_title(b"<title>\n  Banjir   di Bekasi </title>") == "Banjir di Bekasi"
    assert gdelt.page_title(b"<p>no head</p>") is None
    # This server's own network is never read.
    assert gdelt._public("localhost") is False
    assert gdelt.http_title_reader()("http://127.0.0.1/admin") is None


def test_titles_wait_for_the_next_run_beyond_the_batch_and_are_checked_again(ra, app):
    gdelt.poll(Fake(gkg={"NATURAL_DISASTER_FLOODS": FLOODS}), at=AT, reader=Titles())
    # No page read in this run (GDELT_TITLE_BATCH 0 here): two articles wait, hidden.
    assert gdelt.titles_waiting() == 2
    assert ra.get("/api/ra/gdelt").json["items"][0]["articles_count"] == 1
    status = ra.get(CONFIG).json
    assert status["titles"] == {"kept": 1, "dropped": 0, "waiting": 2}
    # Between the hourly reads, the scheduled run checks what waits.
    app.config["GDELT_TITLE_BATCH"] = 1
    titles = Titles()
    done = gdelt.poll_if_due(Fake(), at=AT + timedelta(minutes=10), reader=titles)
    assert (done.titles.checked, done.titles.waiting, len(titles.read)) == (1, 1, 1)
    app.config["GDELT_TITLE_BATCH"] = 0
    # New keywords for floods: its places are checked again.
    settings = admin_config.settings()
    settings.gdelt_keywords = None
    db.session.commit()
    now = ra.get(CONFIG).json
    body = {
        **{key: now[key] for key in ("enabled", "incident_radius_km", "every_days", "themes")},
        "keywords": {"H01": ["genangan"]},
    }
    assert ra.put(CONFIG, json=body).status_code == 200
    assert gdelt.titles_waiting() == 3


def test_a_theme_that_fails_is_reported_and_the_others_read(ra):
    fake = Fake(
        gkg={
            "NATURAL_DISASTER_FLOODS": b"Invalid query",
            "NATURAL_DISASTER_EARTHQUAKE": FLOODS,
        }
    )
    result = gdelt.poll(fake, at=AT)
    assert result.kept == 3 and result.errors == ["NATURAL_DISASTER_FLOODS: GDELT: Invalid query"]
    settings = admin_config.settings()
    assert settings.gdelt_poll_error.startswith("NATURAL_DISASTER_FLOODS")
    assert settings.gdelt_polled_at == AT


def test_the_scheduled_map_read_runs_every_hour_while_on(ra):
    fake = Fake()
    assert gdelt.poll_if_due(fake, at=AT) is not None
    assert gdelt.poll_if_due(fake, at=AT + timedelta(minutes=59)) is None
    assert gdelt.poll_if_due(fake, at=AT + timedelta(minutes=61)) is not None
    admin_config.settings().gdelt_enabled = False
    db.session.commit()
    assert gdelt.poll_if_due(fake, at=AT + timedelta(hours=3)) is None
    # Off in tests unless a feeder is given (GDELT_SCHEDULED).
    admin_config.settings().gdelt_enabled = True
    db.session.commit()
    assert gdelt.poll_if_due(at=AT + timedelta(hours=5)) is None


def doc_answers(city="Jakarta Selatan"):
    return {
        ("timelinevolraw", city): timeline({"20260110": 3, "20261120": 2, "20261121": 0}),
        ("artlist", city): articles(
            ("https://news.example.id/banjir-kemang", "Banjir di Kemang", "20261120T053000Z"),
            ("https://news.example.id/banjir-januari", "Banjir Januari", "20260110T080000Z"),
        ),
    }


def only_floods():
    settings = admin_config.settings()
    settings.gdelt_keywords = {"H01": ["banjir", "flood"]}
    db.session.commit()


def test_the_history_reads_each_city_and_hazard_and_keeps_the_counts(ra, monkeypatch):
    building = create_location(ra, name="Menara Sudirman", **SUDIRMAN)
    create_location(ra, name="Cabang Bandung", **BANDUNG)
    only_floods()
    assert gdelt.due_pairs(AT) == [
        ("bandung", "Bandung", "H01"),
        ("jakarta selatan", "Jakarta Selatan", "H01"),
    ]
    fake = Fake(doc={**doc_answers(), **doc_answers("Bandung")})
    result = gdelt.sync(fake, at=AT)
    assert (result.pairs, result.errors) == (2, [])
    # The past year the first time: the counts and the latest articles.
    assert all("timespan=1y" in url for url in fake.urls) and len(fake.urls) == 4
    read = db.session.get(RaGdeltRead, ("jakarta selatan", "H01"))
    assert (read.read_at, read.held_from) == (AT, date(2025, 11, 23))
    assert gdelt.due_pairs(AT + timedelta(hours=1)) == []

    monkeypatch.setattr(gdelt, "now", lambda: AT)
    found = ra.get(f"/api/ra/locations/{building['id']}/past-disasters?from=2026&to=2026").json
    news = found["gdelt"]
    assert (news["city"], news["source"]) == ("Jakarta Selatan", "The GDELT Project")
    floods = news["hazards"]["H01"]
    assert (floods["articles"], floods["days"], floods["last"]) == (5, 2, "2026-11-20")
    assert floods["items"][0]["title"] == "Banjir di Kemang" and floods["held_from"] == "2025-11-23"
    earlier = ra.get(f"/api/ra/locations/{building['id']}/past-disasters?from=2024&to=2025").json
    assert earlier["gdelt"]["hazards"]["H01"]["articles"] == 0

    # A day later: the days since the last read (8 at least, for daily steps) replace theirs.
    fake = Fake(
        doc={
            ("timelinevolraw", "Jakarta Selatan"): timeline({"20261120": 4, "20261123": 1}),
            ("artlist", "Jakarta Selatan"): articles(),
            ("timelinevolraw", "Bandung"): timeline({}),
            ("artlist", "Bandung"): articles(),
        }
    )
    later = AT + timedelta(days=1)
    gdelt.sync(fake, at=later)
    assert all("timespan=8d" in url for url in fake.urls)
    counts = dict(
        db.session.execute(
            db.select(RaGdeltDaily.day, RaGdeltDaily.count).where(
                RaGdeltDaily.city_key == "jakarta selatan"
            )
        ).all()
    )
    assert counts == {date(2026, 1, 10): 3, date(2026, 11, 20): 4, date(2026, 11, 23): 1}


def test_gdelt_asking_to_slow_down_stops_the_run(ra):
    create_location(ra, name="Menara Sudirman", **SUDIRMAN)
    create_location(ra, name="Cabang Bandung", **BANDUNG)
    only_floods()
    busy = b"Please limit requests to one every 5 seconds or contact kalev.leetaru5@gmail.com."
    fake = Fake(doc={("timelinevolraw", "Bandung"): busy})
    result = gdelt.sync(fake, at=AT)
    assert result.pairs == 0 and len(fake.urls) == 1
    assert result.errors[0].startswith("Bandung, H01: GDELT: Please limit requests")
    read = db.session.get(RaGdeltRead, ("bandung", "H01"))
    assert read.read_at is None and read.error.startswith("GDELT: Please limit")
    # Tried again after 6 hours; Jakarta Selatan, never tried, is still due.
    assert gdelt.due_pairs(AT + timedelta(hours=1)) == [
        ("jakarta selatan", "Jakarta Selatan", "H01")
    ]
    assert len(gdelt.due_pairs(AT + timedelta(hours=7))) == 2
    assert "Please limit" in admin_config.settings().gdelt_history_error


def test_bcm_sets_gdelt(ra):
    create_location(ra, name="Menara Sudirman", **SUDIRMAN)
    view = ra.get(CONFIG).json
    assert (view["enabled"], view["incident_radius_km"], view["every_days"]) == (True, 10.0, 1)
    assert view["themes"] == gdelt.DEFAULT_THEMES and view["keywords"]["H01"][0] == "banjir"
    assert view["history"]["cities"] == 1
    assert view["history"]["pairs"] == view["history"]["due"] == len(gdelt.DEFAULT_KEYWORDS)

    body = {"enabled": True, "incident_radius_km": 5, "every_days": 3, "themes": {}, "keywords": {}}
    bad = ra.put(CONFIG, json={**body, "themes": {"H99": ["TERROR"]}}).json["details"]
    assert bad == {"themes.H99": "H99 is not an RA hazard."}
    bad = ra.put(CONFIG, json={**body, "themes": {"H01": ["floods!"]}}).json["details"]
    assert bad["themes.H01"].startswith("Use GDELT theme names")
    bad = ra.put(CONFIG, json={**body, "keywords": {"H01": ['banjir"']}}).json["details"]
    assert bad["keywords.H01"].endswith("3 to 60 letters, digits or spaces.")

    # Kept counts of a hazard whose keywords change are dropped and read again.
    db.session.add(
        RaGdeltDaily(city_key="jakarta selatan", hazard_code="H01", day=AT.date(), count=2)
    )
    db.session.add(
        RaGdeltDaily(city_key="jakarta selatan", hazard_code="H03", day=AT.date(), count=1)
    )
    db.session.commit()
    keywords = {**gdelt.DEFAULT_KEYWORDS, "H01": ["banjir rob", "Banjir rob", "genangan"]}
    saved = ra.put(
        CONFIG,
        json={
            **body,
            "themes": {"h01": [], "H03": ["natural_disaster_earthquake"]},
            "keywords": keywords,
        },
    )
    assert saved.json["details"] == {"themes.h01": "h01 is not an RA hazard."}
    saved = ra.put(
        CONFIG,
        json={**body, "themes": {"H03": ["natural_disaster_earthquake"]}, "keywords": keywords},
    ).json
    assert saved["themes"] == {"H03": ["NATURAL_DISASTER_EARTHQUAKE"]}
    assert saved["keywords"]["H01"] == ["banjir rob", "genangan"]
    assert (saved["incident_radius_km"], saved["every_days"]) == (5.0, 3)
    left = db.session.scalars(db.select(RaGdeltDaily.hazard_code)).all()
    assert left == ["H03"]
    event = db.session.scalars(
        db.select(AuditEvent).filter_by(event="ra.gdelt_settings_updated")
    ).one()
    assert set(event.detail["changed"]) == {
        "incident_radius_km",
        "every_days",
        "themes",
        "keywords",
    }
    # The defaults again: stored as null, so later default changes reach it.
    ra.put(
        CONFIG, json={**body, "themes": gdelt.DEFAULT_THEMES, "keywords": gdelt.DEFAULT_KEYWORDS}
    )
    settings = admin_config.settings()
    assert settings.gdelt_themes is None and settings.gdelt_keywords is None
    assert ra.post(f"{CONFIG}/read").json["polled_at"] is None

    sign_in(ra, RINA, roles=("bcm_user",))
    assert ra.put(CONFIG, json=body).status_code == 403


def test_the_reader_waits_between_requests_and_tries_a_429_once_more(app, monkeypatch):
    """GDELT counts requests per address over both APIs: a DOC request waits 5.5 seconds after
    any request, a map read included. A 429 is asked again once after a longer wait."""
    import io
    import urllib.error

    slept = []
    clock = {"now": 100.0}
    monkeypatch.setattr(gdelt.time, "sleep", lambda seconds: slept.append(round(seconds, 1)))
    monkeypatch.setattr(gdelt.time, "monotonic", lambda: clock["now"])
    monkeypatch.setitem(gdelt._LAST_REQUEST, "at", 0.0)
    answers = []

    def urlopen(request, timeout):
        answer = answers.pop(0)
        if answer == 429:
            raise urllib.error.HTTPError(request.full_url, 429, "Too Many Requests", {}, None)
        return io.BytesIO(answer)

    monkeypatch.setattr(gdelt.urllib.request, "urlopen", urlopen)
    with app.app_context():
        gkg, doc = (
            gdelt.http_feeder(gdelt.GKG_PAUSE_SECONDS),
            gdelt.http_feeder(gdelt.DOC_PAUSE_SECONDS),
        )
        answers.extend([b"{}", b"{}"])
        gkg("https://api.gdeltproject.org/api/v1/gkg_geojson?QUERY=TERROR")
        clock["now"] += 1.0
        # The DOC request comes a second after the map read: it waits the rest of 5.5 s.
        doc("https://api.gdeltproject.org/api/v2/doc/doc?query=x")
        assert slept == [4.5]
        # A 429, then an answer: asked again after the longer wait.
        slept.clear()
        clock["now"] += 10.0
        answers.extend([429, b'{"ok": 1}'])
        assert doc("https://api.gdeltproject.org/api/v2/doc/doc?query=y") == b'{"ok": 1}'
        assert slept[0] == gdelt.BUSY_WAIT_SECONDS
        # Two in a row: the run stops.
        answers.extend([429, 429])
        with pytest.raises(gdelt.GdeltBusy):
            doc("https://api.gdeltproject.org/api/v2/doc/doc?query=z")


def test_the_map_has_incident_news_only_with_the_incident_radius(ra):
    """A robbery (H16, an incident) 1 km from the building is listed with it; one 5 km away
    isn't (2 km). A flood is news of a disaster: not read, not shown (BMKG, GDACS and FIRMS
    cover disasters)."""
    settings = admin_config.settings()
    settings.gdelt_incident_radius_km = 2
    db.session.execute(db.delete(RaHazardType).where(RaHazardType.hazard_code == "H01"))
    db.session.commit()
    sudirman = create_location(ra, name="Menara Sudirman", **SUDIRMAN)
    near = feature(106.83, -6.2088, "https://x.example.id/perampokan-minimarket-setiabudi",
                   name="Setiabudi, Jakarta Raya, Indonesia")  # fmt: skip
    far = feature(106.8665, -6.2088, "https://x.example.id/perampokan-di-jatinegara",
                  name="Jatinegara, Jakarta Raya, Indonesia")  # fmt: skip
    flood = feature(106.8665, -6.2088, "https://x.example.id/banjir-jatinegara",
                    name="Jatinegara, Jakarta Raya, Indonesia")  # fmt: skip
    fake = Fake(
        gkg={
            "CRIME_COMMON_ROBBERY": {"type": "FeatureCollection", "features": [near, far]},
            "NATURAL_DISASTER_FLOODS": {"type": "FeatureCollection", "features": [flood]},
        }
    )
    gdelt.poll(fake, at=AT, reader=Titles({}))
    # Floods (a disaster) aren't even asked for.
    assert not any("NATURAL_DISASTER_FLOODS" in url for url in fake.urls)
    assert any("CRIME_COMMON_ROBBERY" in url for url in fake.urls)
    report = ra.get("/api/ra/gdelt").json
    assert report["radius_km"] == 2.0 and "H01" not in report["hazards"]
    items = {item["key"]: item for item in report["items"]}
    assert set(items) == {"-6.2088,106.8300", "-6.2088,106.8665"}
    setiabudi = items["-6.2088,106.8300"]
    assert (setiabudi["kind"], setiabudi["radius_km"], setiabudi["hazards"]) == (
        "incident",
        2.0,
        ["H16"],
    )
    assert [place["id"] for place in setiabudi["places"]] == [sudirman["id"]]
    assert items["-6.2088,106.8665"]["places"] == []

    # BCM widens the incident radius: Jatinegara's robbery reaches the building.
    now = ra.get(CONFIG).json
    assert now["incident_radius_km"] == 2.0 and now["hazard_types"]["H16"] == "incident"
    assert "radius_km" not in now
    body = {key: now[key] for key in ("enabled", "every_days", "themes", "keywords")}
    assert ra.put(CONFIG, json={**body, "incident_radius_km": 6}).status_code == 200
    report = ra.get("/api/ra/gdelt").json
    assert {item["key"]: item for item in report["items"]}["-6.2088,106.8665"]["places"]
    # A hazard BCM sets as a disaster leaves the map.
    ra.put("/api/admin/sites-config/hazard-types", json={"types": {"H16": "disaster"}})
    assert ra.get("/api/ra/gdelt").json["items"] == []
