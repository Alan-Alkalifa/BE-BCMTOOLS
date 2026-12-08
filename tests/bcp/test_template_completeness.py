"""BCP > Manage: what the template ver.23 tabs still miss before Submit (D74) and the Ketua RTF/IMT
of the Sign-off taken from the Crisis teams tab (D79)."""

from app.extensions import db
from app.models import BcpPlan
from tests.bcp.test_template_sections import BASE, plan  # noqa: F401 (fixture)


def _teams(client, body, imt, rtf, **extra):
    saved = client.put(
        f"{BASE}/{body['id']}/sections/teams",
        json={
            "revision": body["revision"],
            "imt": imt,
            "rtf": rtf,
            "director": extra.get("director", {}),
            "cct_head": extra.get("cct_head", {}),
        },
    )
    assert saved.status_code == 200, saved.json
    return saved.json


def test_new_plan_misses_what_the_template_needs(plan):  # noqa: F811
    _, body = plan
    missing = body["missing"]
    assert missing["locations"] == [
        "Upload the map of the alternate location (Appendix 8).",
        "Upload the floor layout of the alternate location (Appendix 9).",
        "Upload the assembly area of the main location (Appendix 10).",
    ]
    assert missing["recovery"] == []
    assert "IMT: at least 1 Ketua." in missing["teams"]
    assert "IMT: at least 1 Ketua Alternatif." in missing["teams"]
    assert "Enter the director of the unit (Appendix 5)." in missing["teams"]
    assert "Enter the CCT Head of the unit (Appendix 5)." in missing["teams"]
    assert missing["staff"][0] == "Add at least one staff member at the alternate location."
    # The minimum staff is there from the BIA's staff required; only the skills are asked.
    assert "Set the skills needed for Kliring." in missing["staff"]
    assert not any("minimum staff" in item for item in missing["staff"])
    assert missing["contacts"] == []
    assert missing["readiness"] == []
    assert missing["document"] == ["Enter the rationale of the Proposal for Approval."]


def test_missing_building_and_recovery_are_listed(plan):  # noqa: F811
    client, body = plan
    # A building from the master can't be emptied on the form: this one is typed by hand.
    body = _with_modes(client, body, main="office", alt="office", linked=False)
    site = {"building": "", "address": ""}
    body = client.put(
        f"{BASE}/{body['id']}/sections/locations",
        json={"revision": body["revision"], "main": site, "alt": site},
    ).json
    assert "Enter the building and address of the main location." in body["missing"]["locations"]
    assert (
        "Enter the building and address of the alternate location." in body["missing"]["locations"]
    )
    kliring = next(fn for fn in body["functions"] if fn["name"] == "Kliring")
    body = client.put(
        f"{BASE}/{body['id']}/sections/recovery",
        json={"revision": body["revision"], "rows": [{"function_id": kliring["id"]}]},
    ).json
    assert body["missing"]["recovery"] == ["Set the priority, order and unit of Kliring."]


def test_typed_ketua_cannot_sign(plan):  # noqa: F811
    client, body = plan
    typed = {"name": "Budi", "position": "Head", "phone_mobile": "0811", "crisis_role": "lead"}
    body = _teams(client, body, [typed], [typed])
    assert "The IMT lead must be a user to sign." in body["missing"]["teams"]
    assert "The RTF lead must be a user to sign." in body["missing"]["teams"]
    steps = {s["code"]: s for s in body["steps"]}
    assert steps["rtf_lead"]["user"] is None and steps["rtf_lead"]["from_teams"] is True


def test_two_ketua_in_a_team_warns(plan):  # noqa: F811
    client, body = plan
    me = body["coordinator"]["id"]
    lead = {"user_id": me, "name": "Alan", "position": "Head", "phone_mobile": "0811"}
    body = _teams(
        client, body, [], [{**lead, "crisis_role": "lead"}, {**lead, "crisis_role": "lead"}]
    )
    assert "Only one lead per team (RTF)." in body["missing"]["teams"]


def test_signoff_takes_ketua_from_crisis_teams(plan):  # noqa: F811
    client, body = plan
    steps = {s["code"]: s for s in body["steps"]}
    assert steps["rtf_lead"]["user"]["id"] == body["coordinator"]["id"]
    assert steps["rtf_lead"]["pickable"] is False and steps["rtf_lead"]["from_teams"] is True
    assert not any("Ketua RTF" in m for m in body["missing"]["summary"])


def test_summary_rejects_plan_role_picks(plan):  # noqa: F811
    client, body = plan
    response = client.put(
        f"{BASE}/{body['id']}/summary",
        json={
            "revision": body["revision"],
            "name": body["name"],
            "signoff_users": {"rtf_lead": body["coordinator"]["id"]},
        },
    )
    assert response.status_code == 422 and "signoff_users.rtf_lead" in response.json["details"]


def _with_modes(client, body, main=None, alt=None, *, linked=True):
    """Set the location modes as the BIA gives them, then read the BCP again. `linked=False`:
    no office building from the master, so the coordinator types building and address."""
    row = db.session.get(BcpPlan, body["id"])
    sites = dict(row.locations)
    sites["main"] = {**sites["main"], "mode": main}
    sites["alt"] = {**sites["alt"], "mode": alt}
    if not linked:
        for which in ("main", "alt"):
            sites[which] = {**sites[which], "location_id": None}
    row.locations = sites
    db.session.commit()
    return client.get(f"{BASE}/{body['id']}").json


def test_a_work_from_home_alternate_needs_no_building_map_or_layout(plan):  # noqa: F811
    client, body = plan
    body = _with_modes(client, body, main="office", alt="work_from_home", linked=False)
    site = {"building": "", "address": ""}
    body = client.put(
        f"{BASE}/{body['id']}/sections/locations",
        json={"revision": body["revision"], "main": site, "alt": site},
    ).json
    assert body["missing"]["locations"] == [
        "Enter the building and address of the main location.",
        "Upload the assembly area of the main location (Appendix 10).",
    ]


def test_a_work_from_home_main_location_needs_no_assembly_area(plan):  # noqa: F811
    client, body = plan
    body = _with_modes(client, body, main="work_from_home", alt="office")
    assert body["missing"]["locations"] == [
        "Upload the map of the alternate location (Appendix 8).",
        "Upload the floor layout of the alternate location (Appendix 9).",
    ]


def test_a_hyspace_location_without_a_site_still_needs_its_building(plan):  # noqa: F811
    client, body = plan
    body = _with_modes(client, body, main="office", alt="hyspace", linked=False)
    site = {"building": "", "address": ""}
    body = client.put(
        f"{BASE}/{body['id']}/sections/locations",
        json={"revision": body["revision"], "main": site, "alt": site},
    ).json
    assert (
        "Enter the building and address of the alternate location." in body["missing"]["locations"]
    )
    assert "Upload the map of the alternate location (Appendix 8)." in body["missing"]["locations"]


def test_the_form_cannot_change_the_mode_from_the_bia(plan):  # noqa: F811
    client, body = plan
    site = {"building": "", "address": "", "mode": "work_from_home"}
    body = client.put(
        f"{BASE}/{body['id']}/sections/locations",
        json={"revision": body["revision"], "main": site, "alt": site},
    ).json
    assert body["locations"]["alt"]["mode"] == "office"
    assert "Upload the map of the alternate location (Appendix 8)." in body["missing"]["locations"]


def test_a_person_is_asked_only_for_what_is_empty(plan):  # noqa: F811
    client, body = plan
    me = body["coordinator"]["id"]
    lead = {"user_id": me, "name": "Alan", "crisis_role": "lead"}
    body = _teams(
        client,
        body,
        [],
        [
            {**lead, "position": "Head", "phone_mobile": ""},
            {"name": "Budi", "position": "", "phone_mobile": "0811", "crisis_role": "member"},
            {"name": "Sari", "position": "", "phone_mobile": "", "crisis_role": "member"},
        ],
    )
    teams = body["missing"]["teams"]
    assert "Alan: enter the mobile number." in teams
    assert "Budi: enter the position." in teams
    assert "Sari: enter the position and mobile number." in teams


def test_staff_asks_for_the_minimum_only_when_it_is_empty(plan):  # noqa: F811
    client, body = plan
    kliring = next(fn for fn in body["functions"] if fn["name"] == "Kliring")
    row = db.session.get(BcpPlan, body["id"])
    fn = next(f for f in row.functions if f.id == kliring["id"])
    fn.min_staff, fn.skills = None, "Kliring SKNBI"
    db.session.commit()
    body = client.get(f"{BASE}/{body['id']}").json
    assert "Set the minimum staff for Kliring." in body["missing"]["staff"]
