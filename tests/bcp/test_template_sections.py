"""BCP > Manage: the template ver.23 tabs (Rencana 5): what a new BCP gets from its BIA and the
configuration, the fill button for older BCPs (D77), and saving each section."""

from datetime import date, datetime

import pytest

from app.extensions import db
from app.models import BcpHistory, BcpPlan, BiancaDependency, RaLocation
from app.services.bcp import config as bcp_config
from tests.bcp.factories import make_final_bia
from tests.conftest import ALAN, RINA, make_user, sign_in

BASE = "/api/bcp/plans"


def _bia_with_sites(coordinator, alternate):
    main = RaLocation(name="Graha CIMB Niaga", address="Jl. Jend. Sudirman Kav. 58", code="HO-9001")
    alt = RaLocation(name="Griya Niaga 2", address="Jl. Wahid Hasyim Blok B4 No. 3", code="HO-9002")
    db.session.add_all([main, alt])
    db.session.flush()
    bia = make_final_bia(
        coordinator,
        alternate=alternate,
        functions=(
            ("Laporan", "1 day", ()),
            ("Setelmen", "4 hours", ()),
            ("Kliring", "2 hours", ()),
        ),
    )
    bia.main_location_id, bia.main_floor, bia.main_location_mode = main.id, "Lt. 10", "office"
    bia.alt_location_id, bia.alt_floor, bia.alt_location_mode = alt.id, "Lt. 3", "office"
    for fn in bia.functions:
        fn.staff_required = 3
    kliring = next(fn for fn in bia.functions if fn.name == "Kliring")
    kliring.dependencies.append(
        BiancaDependency(seq=1, up_name="PT Jalin Pembayaran", up_outsourced="Yes")
    )
    db.session.commit()
    return bia


@pytest.fixture
def plan(client):
    bcp_config.seed()
    db.session.commit()
    rina = make_user(RINA, roles=("bcm_user",), job_title="Trade Ops Lead", mobile_phone="0812")
    user = sign_in(client, ALAN, roles=("bcm_user",))
    make_user(ALAN, roles=None, job_title="Trade Ops Head", mobile_phone="0811")
    bia = _bia_with_sites(user, rina)
    created = client.post(BASE, json={"bia_id": bia.id})
    assert created.status_code == 201, created.json
    return client, created.json


def test_create_fills_the_template_sections(plan):
    _, body = plan
    assert body["locations"]["main"]["building"] == "Graha CIMB Niaga"
    assert body["locations"]["alt"]["address"] == "Jl. Wahid Hasyim Blok B4 No. 3"
    assert body["locations"]["alt"]["floor_room"] == "Lt. 3"
    rtf = [(p["crisis_role"], p["name"]) for p in body["people"] if p["team"] == "rtf"]
    assert rtf == [("lead", "Alan Alkalifa"), ("alternate", "Rina")]
    lead = next(p for p in body["people"] if p["crisis_role"] == "lead")
    assert lead["position"] == "Trade Ops Head" and lead["phone_mobile"] == "0811"
    critical = sorted(
        (fn for fn in body["functions"] if fn["critical"]), key=lambda fn: fn["recovery_order"]
    )
    assert [fn["name"] for fn in critical] == ["Kliring", "Setelmen"]
    assert critical[0]["recovery_unit"] == "Trade Operations"
    assert all(fn["min_staff"] == 3 for fn in body["functions"])
    kinds = [c["kind"] for c in body["contacts"]]
    assert kinds.count("internal") == 7 and kinds.count("emergency") == 15
    external = [c for c in body["contacts"] if c["kind"] == "external"]
    assert [(c["name"], c["source"]) for c in external] == [("PT Jalin Pembayaran", "bia")]
    kinds = [r["kind"] for r in body["readiness"]]
    assert kinds.count("need") == 6 and kinds.count("checklist") == 14
    assert [(h["version_label"], h["changed_sections"]) for h in body["history"]] == [
        ("1.0", "Dokumen baru")
    ]
    assert body["needs_fill"] is False


def test_fill_template_only_fills_what_is_empty(plan):
    client, body = plan
    row = db.session.get(BcpPlan, body["id"])
    row.people.clear()
    row.contacts.clear()
    row.history.clear()
    row.locations = None
    db.session.commit()
    body = client.get(f"{BASE}/{body['id']}").json
    assert body["needs_fill"] is True
    filled = client.post(f"{BASE}/{body['id']}/fill-template", json={"revision": body["revision"]})
    assert filled.status_code == 200, filled.json
    counts = (len(filled.json["people"]), len(filled.json["contacts"]), len(filled.json["history"]))
    assert counts == (2, 23, 1) and filled.json["locations"]["main"]["building"]
    assert filled.json["events"][0]["action"] == "template_filled"
    again = client.post(
        f"{BASE}/{body['id']}/fill-template", json={"revision": filled.json["revision"]}
    ).json
    assert (len(again["people"]), len(again["contacts"]), len(again["history"])) == counts
    assert again["needs_fill"] is False


def test_a_custom_history_label_counts_as_the_first_version(plan):
    """Labels are free text on the Document tab: one without ".0" is still the document's own."""
    client, body = plan
    row = db.session.get(BcpPlan, body["id"])
    row.history[0].version_label = "Rev A"
    db.session.commit()
    body = client.get(f"{BASE}/{body['id']}").json
    assert body["needs_fill"] is False
    filled = client.post(f"{BASE}/{body['id']}/fill-template", json={"revision": body["revision"]})
    assert filled.status_code == 200, filled.json
    assert [(h["version_label"], h["changed_sections"]) for h in filled.json["history"]] == [
        ("Rev A", "Dokumen baru")
    ]


def test_a_history_of_sync_rows_only_still_gets_its_first_version(plan):
    """A sync on an empty history writes "1.0": that is not the document's first version."""
    client, body = plan
    row = db.session.get(BcpPlan, body["id"])
    row.history.clear()
    db.session.flush()
    row.history.append(
        BcpHistory(
            seq=1,
            version_label="1.0",
            date=date.today(),
            changed_sections="Synced from BIA-2026-0002",
            revised_by="Alan Alkalifa",
        )
    )
    db.session.commit()
    body = client.get(f"{BASE}/{body['id']}").json
    assert body["needs_fill"] is True
    filled = client.post(f"{BASE}/{body['id']}/fill-template", json={"revision": body["revision"]})
    assert filled.status_code == 200, filled.json
    assert [h["changed_sections"] for h in filled.json["history"]] == [
        "Dokumen baru",
        "Synced from BIA-2026-0002",
    ]
    assert filled.json["needs_fill"] is False


def test_fill_template_needs_a_draft_and_the_revision(plan):
    client, body = plan
    stale = client.post(f"{BASE}/{body['id']}/fill-template", json={"revision": 99})
    assert stale.status_code == 409
    sign_in(client, {"email": "viewer@example.co.id", "name": "Vera"}, roles=("bcm_management",))
    refused = client.post(f"{BASE}/{body['id']}/fill-template", json={"revision": body["revision"]})
    assert refused.status_code == 403
    assert date.today()  # keep the import used for the history dates below


# --- Saving the sections (Task 2) ----------------------------------------------------


def _critical(body):
    return [fn for fn in body["functions"] if fn["critical"]]


def _bodies(body):
    me = body["coordinator"]["id"]
    fn = _critical(body)[0]["id"]
    person = {"user_id": me, "name": "Alan Alkalifa", "position": "Head", "phone_mobile": "0811"}
    site = {"building": "Gedung A", "floor_room": "Lt. 2 - R. Rapat", "address": "Jl. A"}
    return {
        "locations": (
            {"main": site, "alt": {**site, "building": "Gedung B"}, "layout_note": "8 PC"},
            lambda v: v["locations"]["alt"]["floor_room"] == "Lt. 2 - R. Rapat",
        ),
        "recovery": (
            {
                "rows": [
                    {
                        "function_id": fn,
                        "recovery_priority": 1,
                        "recovery_order": 2,
                        "recovery_unit": "Unit X",
                    }
                ]
            },
            lambda v: next(f for f in v["functions"] if f["id"] == fn)["recovery_order"] == 2,
        ),
        "teams": (
            {
                "imt": [{**person, "crisis_role": "lead"}],
                "rtf": [{**person, "crisis_role": "lead"}],
                "director": {"name": "Direktur", "position": "Director"},
                "cct_head": {"name": "CCT Head", "phone": "0813"},
            },
            lambda v: (
                [p["team"] for p in v["people"]] == ["imt", "rtf"]
                and v["escalation"]["cct_head"]["name"] == "CCT Head"
            ),
        ),
        "staff": (
            {
                "alt": [person],
                "main": [],
                "functions": [{"function_id": fn, "min_staff": 2, "skills": "SIBS"}],
            },
            lambda v: (
                next(f for f in v["functions"] if f["id"] == fn)["skills"] == "SIBS"
                and any(p["team"] == "staff_alt" for p in v["people"])
            ),
        ),
        "contacts": (
            {"internal": [{"name": "BCM"}], "external": [], "emergency": [{"name": "112"}]},
            lambda v: [c["kind"] for c in v["contacts"]] == ["internal", "emergency"],
        ),
        "readiness": (
            {
                "needs": [{"category": "applications", "item": "Aplikasi", "note": "SIBS"}],
                "checklist": [{"item": "Listrik"}],
            },
            lambda v: [r["kind"] for r in v["readiness"]] == ["need", "checklist"],
        ),
        "document": (
            {
                "history": [
                    {
                        "version_label": "1.0",
                        "date": "2026-11-29",
                        "changed_sections": "Dokumen baru",
                        "revised_by": "Alan",
                    }
                ],
                "rational": "Penyesuaian struktur",
                "changes": [],
            },
            lambda v: v["proposal"]["rational"] == "Penyesuaian struktur",
        ),
    }


@pytest.mark.parametrize(
    "section", ["locations", "recovery", "teams", "staff", "contacts", "readiness", "document"]
)
def test_save_each_section_round_trip(plan, section):
    client, body = plan
    value, check = _bodies(body)[section]
    saved = client.put(
        f"{BASE}/{body['id']}/sections/{section}", json={"revision": body["revision"], **value}
    )
    assert saved.status_code == 200, saved.json
    assert check(saved.json)
    assert saved.json["revision"] == body["revision"] + 1
    assert saved.json["events"][0]["detail"]["section"] == section


def test_saving_locations_keeps_the_building_link(plan):
    client, body = plan
    linked = body["locations"]["main"]["location_id"]
    value, _ = _bodies(body)["locations"]
    saved = client.put(
        f"{BASE}/{body['id']}/sections/locations", json={"revision": body["revision"], **value}
    ).json
    assert saved["locations"]["main"]["location_id"] == linked
    # The BIA's office building stays as the BIA has it; the unit's own details are saved.
    main = saved["locations"]["main"]
    assert (main["building"], main["address"]) == ("Graha CIMB Niaga", "Jl. Jend. Sudirman Kav. 58")
    assert main["floor_room"] == "Lt. 2 - R. Rapat"


def test_a_site_typed_by_hand_keeps_what_the_coordinator_enters(plan):
    # Hyspace without a site: the BIA names no building, so the coordinator types it.
    client, body = plan
    row = db.session.get(BcpPlan, body["id"])
    row.locations = {
        **row.locations,
        "alt": {**row.locations["alt"], "location_id": None, "mode": "hyspace", "building": ""},
    }
    db.session.commit()
    body = client.get(f"{BASE}/{body['id']}").json
    value, _ = _bodies(body)["locations"]
    saved = client.put(
        f"{BASE}/{body['id']}/sections/locations", json={"revision": body["revision"], **value}
    ).json
    assert saved["locations"]["alt"]["building"] == "Gedung B"


def test_unknown_crisis_role_and_function_are_rejected(plan):
    client, body = plan
    bad_role = client.put(
        f"{BASE}/{body['id']}/sections/teams",
        json={
            "revision": body["revision"],
            "imt": [{"name": "X", "crisis_role": "boss"}],
            "rtf": [],
            "director": {},
            "cct_head": {},
        },
    )
    assert bad_role.status_code == 422
    assert bad_role.json["details"]["imt.0.crisis_role"] == "Not a crisis role of this team."
    bad_fn = client.put(
        f"{BASE}/{body['id']}/sections/recovery",
        json={"revision": body["revision"], "rows": [{"function_id": 999999}]},
    )
    assert bad_fn.status_code == 422


def test_sections_need_a_draft_and_the_coordinator(plan):
    client, body = plan
    value, _ = _bodies(body)["document"]
    stale = client.put(f"{BASE}/{body['id']}/sections/document", json={"revision": 99, **value})
    assert stale.status_code == 409
    unknown = client.put(f"{BASE}/{body['id']}/sections/nope", json={"revision": body["revision"]})
    assert unknown.status_code == 404
    sign_in(client, {"email": "viewer@example.co.id", "name": "Vera"}, roles=("bcm_management",))
    refused = client.put(
        f"{BASE}/{body['id']}/sections/document", json={"revision": body["revision"], **value}
    )
    assert refused.status_code == 403


# --- Sync and Move keep the template entries (Task 5) ---------------------------------------


def _renewal(coordinator, alternate):
    other = RaLocation(name="Menara Sentraya", address="Jl. Iskandarsyah Raya", code="HO-9003")
    db.session.add(other)
    db.session.flush()
    bia = make_final_bia(
        coordinator,
        alternate=alternate,
        ref_no="BIA-2026-0002",
        finalised_at=datetime(2026, 11, 25),
        functions=(
            ("Kliring", "2 hours", ()),
            ("Setelmen", "4 hours", ()),
            ("Rekonsiliasi", "1 hour", ()),
        ),
    )
    bia.main_location_id, bia.main_floor = other.id, "Lt. 5"
    same_alt = db.session.scalar(db.select(RaLocation).where(RaLocation.code == "HO-9002"))
    bia.alt_location_id, bia.alt_floor, bia.alt_location_mode = same_alt.id, "Lt. 3", "office"
    for fn in bia.functions:
        fn.staff_required = 5
    db.session.commit()
    return bia


def test_sync_keeps_template_entries_and_refreshes_the_building(plan):
    from app.models import BcpPlan as Plan

    client, body = plan

    def editable(site):
        return {key: value for key, value in site.items() if key != "location_id"}

    site = dict(editable(body["locations"]["main"]), ext="1234")
    body = client.put(
        f"{BASE}/{body['id']}/sections/locations",
        json={
            "revision": body["revision"],
            "main": site,
            "alt": editable(body["locations"]["alt"]),
        },
    ).json
    kliring = next(fn for fn in body["functions"] if fn["name"] == "Kliring")
    body = client.put(
        f"{BASE}/{body['id']}/sections/staff",
        json={
            "revision": body["revision"],
            "alt": [],
            "main": [],
            "functions": [{"function_id": kliring["id"], "min_staff": 4, "skills": "SIBS"}],
        },
    ).json
    row = db.session.get(Plan, body["id"])
    from app.models import User

    bia = _renewal(db.session.get(User, row.coordinator_id), db.session.get(User, row.alternate_id))
    preview = client.get(f"{BASE}/{body['id']}/sync-preview").json
    assert preview["locations"] == [
        {
            "which": "main",
            "before": "Graha CIMB Niaga, Jl. Jend. Sudirman Kav. 58",
            "after": "Menara Sentraya, Jl. Iskandarsyah Raya",
        }
    ]
    synced = client.post(
        f"{BASE}/{body['id']}/sync", json={"revision": body["revision"], "bia_id": bia.id}
    ).json
    functions = {fn["name"]: fn for fn in synced["functions"]}
    assert functions["Kliring"]["skills"] == "SIBS" and functions["Kliring"]["min_staff"] == 4
    new = functions["Rekonsiliasi"]
    assert new["min_staff"] == 5
    assert (
        new["recovery_order"]
        == max(
            fn["recovery_order"] or 0 for name, fn in functions.items() if name != "Rekonsiliasi"
        )
        + 1
    )
    assert synced["locations"]["main"]["building"] == "Menara Sentraya"
    assert synced["locations"]["main"]["ext"] == "1234"
    assert synced["history"][-1]["changed_sections"] == "Synced from BIA-2026-0002"
    assert len(synced["history"]) == 2


def test_move_keeps_template_entries(plan):
    from tests.bcp.factories import make_active_config

    client, body = plan
    people = len(body["people"])
    version = make_active_config(lambda payload: None)
    moved = client.post(
        f"{BASE}/{body['id']}/move-version",
        json={"revision": body["revision"], "version_id": version.id},
    )
    assert moved.status_code == 200, moved.json
    assert len(moved.json["people"]) == people
    assert moved.json["locations"] == body["locations"]


# --- Final review fixes ------------------------------------------------------------------------


def test_sync_keeps_a_typed_building_when_the_bia_has_none(plan):
    from app.models import BcpPlan as Plan
    from app.models import User

    client, body = plan
    row = db.session.get(Plan, body["id"])
    sites = dict(row.locations)
    sites["alt"] = {
        **sites["alt"],
        "location_id": None,
        "building": "Rumah Ketua",
        "address": "Jl. X",
    }
    row.locations = sites
    db.session.commit()
    bia = _renewal(db.session.get(User, row.coordinator_id), db.session.get(User, row.alternate_id))
    bia.alt_location_id, bia.alt_location_mode = None, "work_from_home"
    db.session.commit()
    body = client.get(f"{BASE}/{body['id']}").json
    preview = client.get(f"{BASE}/{body['id']}/sync-preview").json
    assert [change["which"] for change in preview["locations"]] == ["main"]
    synced = client.post(
        f"{BASE}/{body['id']}/sync", json={"revision": body["revision"], "bia_id": bia.id}
    ).json
    assert synced["locations"]["alt"]["building"] == "Rumah Ketua"
    assert synced["locations"]["alt"]["address"] == "Jl. X"
    # The mode follows the BIA (D88): Work From Home needs no alternate map or floor layout.
    assert synced["locations"]["alt"]["mode"] == "work_from_home"
    assert not any("alternate location" in item for item in synced["missing"]["locations"])


def test_a_new_bcp_from_a_bia_without_staff_required_needs_no_fill(client):
    bcp_config.seed()
    db.session.commit()
    user = sign_in(client, ALAN, roles=("bcm_user",))
    bia = make_final_bia(user, functions=(("Kliring", "2 hours", ()), ("Laporan", "1 day", ())))
    assert all(fn.staff_required is None for fn in bia.functions)
    body = client.post(BASE, json={"bia_id": bia.id}).json
    assert all(fn["min_staff"] is None for fn in body["functions"])
    assert body["needs_fill"] is False
    assert any("minimum staff" in item for item in body["missing"]["staff"])


def test_fill_gives_an_old_bcp_the_bia_staff_and_the_default_contacts(plan):
    from app.models import BcpContact, BcpHistory

    client, body = plan
    row = db.session.get(BcpPlan, body["id"])
    for fn in row.functions:
        fn.staff_required = fn.min_staff = None
    row.contacts.clear()
    row.history.clear()
    db.session.flush()
    # As a sync before the fill would: one external party and one history row.
    row.contacts.append(BcpContact(seq=1, kind="external", name="PT Jalin", source="bia"))
    row.history.append(
        BcpHistory(
            seq=1,
            version_label="1.1",
            date=date(2026, 11, 29),
            changed_sections="Synced from BIA-2026-0002",
            revised_by="Alan",
        )
    )
    db.session.commit()
    body = client.get(f"{BASE}/{body['id']}").json
    assert body["needs_fill"] is True
    filled = client.post(f"{BASE}/{body['id']}/fill-template", json={"revision": body["revision"]})
    assert filled.status_code == 200, filled.json
    filled = filled.json
    assert all(fn["min_staff"] == 3 for fn in filled["functions"])
    kinds = [c["kind"] for c in filled["contacts"]]
    assert kinds.count("internal") == 7 and kinds.count("emergency") == 15
    assert kinds.count("external") == 1
    assert "Dokumen baru" in [h["changed_sections"] for h in filled["history"]]
    assert filled["needs_fill"] is False
