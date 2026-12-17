"""Master data > Master hazard: what counts as each hazard per source, kept where each source
reads it, one hazard per value."""

from app.extensions import db
from app.models import AuditEvent
from app.services.ra import admin_config, bmkg, dibi, gdacs, historical
from tests.conftest import ALAN, RINA, sign_in
from tests.ra.ra_seed import seed_ra_formula

URL = "/api/admin/ra-config/hazard-links"
NOTHING = {"bnpb": [], "gdacs": [], "bmkg": [], "firms": [], "who": [], "openaq": []}


def bcm(client):
    seed_ra_formula()
    sign_in(client, ALAN, roles=("bcm_admin",))
    return client


def rows(answer):
    return {row["code"]: row for row in answer.json["hazards"]}


def links(row, **changes):
    return {**{key: row[key] for key in NOTHING}, **changes}


def test_every_hazard_shows_its_links_and_the_values_to_pick_from(client):
    admin = bcm(client)
    answer = admin.get(URL)
    assert answer.status_code == 200, answer.json
    found = rows(answer)
    assert found["H01"]["bnpb"] == ["banjir", "banjir bandang"]
    assert found["H01"]["gdacs"] == ["FL"]
    assert found["H03"]["bmkg"] == ["quake"]
    assert found["H06"]["bmkg"] == ["weather"]
    assert found["H09"]["firms"] == ["fires"]
    assert found["H11"]["who"] == ["news"]
    assert found["H10"]["openaq"] == ["air"]
    assert found["H01"]["type"] == "disaster" and found["H01"]["group"]
    options = answer.json["options"]
    assert {"value": "TC", "label": "Tropical cyclones"} in options["gdacs"]
    assert {"value": "banjir", "label": "Banjir"} in options["bnpb"]


def test_a_value_picked_for_a_hazard_moves_from_the_one_that_had_it(client):
    admin = bcm(client)
    flash = rows(admin.get(URL))["H02"]
    changed = admin.put(
        f"{URL}/H02",
        json=links(flash, bnpb=[*flash["bnpb"], "banjir bandang"], bmkg=["weather", "quake"]),
    )
    assert changed.status_code == 200, changed.json
    found = rows(changed)
    assert found["H01"]["bnpb"] == ["banjir"]
    assert "banjir bandang" in found["H02"]["bnpb"]
    assert found["H02"]["bmkg"] == ["weather", "quake"]
    assert found["H03"]["bmkg"] == [] and found["H06"]["bmkg"] == []
    assert dibi.hazard_map()["banjir bandang"] == "H02"
    assert admin_config.settings().weather_hazard == "H02"
    assert bmkg.earthquake_hazard_code() == "H02"
    assert historical._mapped("earthquakes") == ["H02"]
    entry = db.session.scalars(
        db.select(AuditEvent).filter_by(event="ra.hazard_links_updated")
    ).one()
    assert entry.detail["hazard"] == "H02"
    assert "banjir bandang" in [name.lower() for name in entry.detail["changed"]["bnpb"]["added"]]


def test_bnpb_and_gdacs_values_may_count_for_nothing_and_defaults_stay_unstored(client):
    admin = bcm(client)
    flood = rows(admin.get(URL))["H01"]
    changed = admin.put(f"{URL}/H01", json=links(flood, bnpb=[], gdacs=[]))
    assert changed.status_code == 200, changed.json
    assert "banjir" not in dibi.hazard_map()
    assert "FL" not in gdacs.hazards_of()
    again = admin.put(f"{URL}/H01", json=links(rows(changed)["H01"], gdacs=["FL"]))
    assert again.status_code == 200
    assert admin_config.settings().gdacs_hazards is None


def test_bmkg_and_fires_cannot_be_left_without_a_hazard(client):
    admin = bcm(client)
    found = rows(admin.get(URL))
    single = (("H03", "bmkg"), ("H06", "bmkg"), ("H09", "firms"), ("H11", "who"), ("H10", "openaq"))
    for code, source in single:
        refused = admin.put(f"{URL}/{code}", json=links(found[code], **{source: []}))
        assert refused.status_code == 422, refused.json
        assert source in refused.json["details"]


def test_without_a_stored_earthquake_hazard_the_name_decides(client):
    bcm(client)
    assert admin_config.settings().quake_hazard is None
    assert bmkg.earthquake_hazard_code() == "H03"
    admin_config.settings().quake_hazard = "H99"
    assert bmkg.earthquake_hazard_code() == "H03"


def test_unknown_hazards_and_values_are_refused(client):
    admin = bcm(client)
    assert admin.put(f"{URL}/H99", json=NOTHING).status_code == 422
    assert admin.put(f"{URL}/H01", json={**NOTHING, "gdacs": ["XX"]}).status_code == 422
    assert admin.put(f"{URL}/H01", json={**NOTHING, "bnpb": ["meteor"]}).status_code == 422
    assert admin.put(f"{URL}/H01", json={"bnpb": []}).status_code == 422


def test_reading_and_changing_need_the_ra_configuration_permissions(client):
    admin = bcm(client)
    sign_in(admin, RINA, roles=("scca_user",))
    assert admin.get(URL).status_code == 403
    assert admin.put(f"{URL}/H01", json=NOTHING).status_code == 403
    sign_in(admin, ALAN, roles=("bcm_admin",))
    del admin.environ_base["HTTP_X_CSRF_TOKEN"]
    assert admin.put(f"{URL}/H01", json=NOTHING).status_code == 403


def test_saving_a_source_setting_without_its_link_keeps_the_link(client):
    admin = bcm(client)
    flash = rows(admin.get(URL))["H02"]
    moved = links(flash, bmkg=["weather"], firms=["fires"], who=["news"], openaq=["air"])
    assert admin.put(f"{URL}/H02", json=moved).status_code == 200
    base = "/api/admin/ra-config"
    for name, body in (
        ("weather", {"enabled": True}),
        ("firms", {"enabled": True, "sources": ["VIIRS_SNPP_NRT"]}),
        ("gdacs", {"enabled": True}),
        ("dibi", {"enabled": True}),
        ("outbreaks", {"enabled": True}),
        ("air-quality", {"enabled": True}),
    ):
        saved = admin.put(f"{base}/{name}", json=body)
        assert saved.status_code == 200, (name, saved.json)
    row = admin_config.settings()
    assert (row.weather_hazard, row.firms_hazard) == ("H02", "H02")
    assert (row.who_hazard, row.openaq_hazard) == ("H02", "H02")
    assert row.gdacs_hazards is None and row.dibi_hazards is None
