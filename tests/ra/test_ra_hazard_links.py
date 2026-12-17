"""Hazards and guides > Data sources: what counts as each hazard per source, kept where each
source reads it, saved for every source at once."""

from app.extensions import db
from app.models import AuditEvent
from app.services.ra import admin_config, bmkg, dibi, gdacs, historical
from tests.conftest import ALAN, RINA, sign_in
from tests.ra.ra_seed import seed_ra_formula
from tests.ra.test_ra_historical import add

URL = "/api/admin/ra-config/hazard-links"


def bcm(client):
    seed_ra_formula()
    sign_in(client, ALAN, roles=("bcm_admin",))
    return client


def linked(answer, source):
    """value -> hazard of the rows of a source that count as one."""
    return {
        row["value"]: row["hazard_code"]
        for row in answer.json["sources"][source]
        if row["hazard_code"]
    }


def saved(answer, **changes):
    """The request that changes `changes` and keeps everything else."""
    body = {
        source: [
            {"value": value, "hazard_code": code} for value, code in linked(answer, source).items()
        ]
        for source in answer.json["sources"]
    }
    for source, links in changes.items():
        body[source] = [{"value": value, "hazard_code": code} for value, code in links.items()]
    return body


def test_each_source_lists_its_values_their_hazard_and_what_is_stored(client):
    admin = bcm(client)
    add("a1", "2026-03-01")
    add("a2", "2025-07-09")
    answer = admin.get(URL)
    assert answer.status_code == 200, answer.json
    assert set(answer.json["sources"]) == {"bnpb", "gdacs", "bmkg", "firms", "who", "openaq"}
    banjir = next(row for row in answer.json["sources"]["bnpb"] if row["value"] == "banjir")
    assert banjir == {
        "value": "banjir",
        "label": "Banjir",
        "hazard_code": "H01",
        "records": 2,
        "last": "2026-03-01",
    }
    assert [row["label"] for row in answer.json["sources"]["gdacs"]][:2] == [
        "Earthquakes",
        "Tropical cyclones",
    ]
    assert linked(answer, "bmkg") == {"quake": "H03", "weather": "H06"}
    assert linked(answer, "firms") == {"fires": "H09"}
    assert linked(answer, "who") == {"news": "H11"}
    assert linked(answer, "openaq") == {"air": "H10"}
    hazard = answer.json["hazards"][0]
    assert hazard["code"] == "H01" and hazard["name"] and hazard["type"] == "disaster"


def test_every_source_is_saved_at_once_and_audited(client):
    admin = bcm(client)
    before = admin.get(URL)
    bnpb = {**linked(before, "bnpb"), "banjir bandang": "H02"}
    del bnpb["banjir"]
    changed = admin.put(
        URL,
        json=saved(
            before,
            bnpb=bnpb,
            bmkg={"quake": "H02", "weather": "H02"},
            firms={"fires": "H02"},
            who={"news": "H02"},
            openaq={"air": "H02"},
        ),
    )
    assert changed.status_code == 200, changed.json
    assert "banjir" not in linked(changed, "bnpb")
    assert dibi.hazard_map()["banjir bandang"] == "H02"
    row = admin_config.settings()
    assert (row.weather_hazard, row.firms_hazard, row.who_hazard, row.openaq_hazard) == ("H02",) * 4
    assert bmkg.earthquake_hazard_code() == "H02"
    assert historical._mapped("earthquakes") == ["H02"]
    entry = db.session.scalars(
        db.select(AuditEvent).filter_by(event="ra.hazard_links_updated")
    ).one()
    assert set(entry.detail["changed"]) == {"bnpb", "bmkg", "firms", "who", "openaq"}
    assert len(entry.detail["changed"]["bnpb"]["removed"]) == 1
    assert len(entry.detail["changed"]["bnpb"]["changed"]) == 1


def test_saving_what_is_there_changes_and_stores_nothing(client):
    admin = bcm(client)
    assert admin.put(URL, json=saved(admin.get(URL))).status_code == 200
    row = admin_config.settings()
    assert row.dibi_hazards is None and row.gdacs_hazards is None and row.quake_hazard is None
    assert not db.session.scalars(
        db.select(AuditEvent).filter_by(event="ra.hazard_links_updated")
    ).all()


def test_gdacs_types_may_count_for_nothing_and_the_defaults_stay_unstored(client):
    admin = bcm(client)
    before = admin.get(URL)
    none = admin.put(URL, json=saved(before, gdacs={}))
    assert none.status_code == 200 and gdacs.hazards_of() == {}
    again = admin.put(URL, json=saved(none, gdacs=linked(before, "gdacs")))
    assert again.status_code == 200
    assert admin_config.settings().gdacs_hazards is None


def test_without_a_stored_earthquake_hazard_the_name_decides(client):
    bcm(client)
    assert admin_config.settings().quake_hazard is None
    assert bmkg.earthquake_hazard_code() == "H03"
    admin_config.settings().quake_hazard = "H99"
    assert bmkg.earthquake_hazard_code() == "H03"


def test_feeds_need_a_hazard_and_unknown_or_repeated_values_are_refused(client):
    admin = bcm(client)
    before = admin.get(URL)
    for source, links in (
        ("bmkg", {"weather": "H06"}),
        ("firms", {}),
        ("who", {}),
        ("openaq", {}),
        ("bnpb", {"meteor": "H01"}),
        ("gdacs", {"XX": "H01"}),
        ("bnpb", {"banjir": "H99"}),
    ):
        refused = admin.put(URL, json=saved(before, **{source: links}))
        assert refused.status_code == 422 and source in refused.json["details"], (source, links)
    twice = saved(before)
    twice["bnpb"].append(twice["bnpb"][0])
    assert admin.put(URL, json=twice).status_code == 422
    assert admin.put(URL, json={"bnpb": []}).status_code == 422


def test_reading_and_changing_need_the_ra_configuration_permissions(client):
    admin = bcm(client)
    body = saved(admin.get(URL))
    sign_in(admin, RINA, roles=("scca_user",))
    assert admin.get(URL).status_code == 403
    assert admin.put(URL, json=body).status_code == 403
    sign_in(admin, ALAN, roles=("bcm_admin",))
    del admin.environ_base["HTTP_X_CSRF_TOKEN"]
    assert admin.put(URL, json=body).status_code == 403


def test_saving_a_source_setting_without_its_link_keeps_the_link(client):
    admin = bcm(client)
    moved = saved(
        admin.get(URL),
        bmkg={"quake": "H03", "weather": "H02"},
        firms={"fires": "H02"},
        who={"news": "H02"},
        openaq={"air": "H02"},
    )
    assert admin.put(URL, json=moved).status_code == 200
    base = "/api/admin/ra-config"
    for name, body in (
        ("weather", {"enabled": True}),
        ("firms", {"enabled": True, "sources": ["VIIRS_SNPP_NRT"]}),
        ("gdacs", {"enabled": True}),
        ("dibi", {"enabled": True}),
        ("outbreaks", {"enabled": True}),
        ("air-quality", {"enabled": True}),
    ):
        answer = admin.put(f"{base}/{name}", json=body)
        assert answer.status_code == 200, (name, answer.json)
    row = admin_config.settings()
    assert (row.weather_hazard, row.firms_hazard) == ("H02", "H02")
    assert (row.who_hazard, row.openaq_hazard) == ("H02", "H02")
    assert row.gdacs_hazards is None and row.dibi_hazards is None
