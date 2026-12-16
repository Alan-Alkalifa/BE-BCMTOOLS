"""RA Branch: the Cabang workbook (one residual risk per hazard, branch matrix, three sign-offs)
on the shared RA tables."""

from datetime import datetime

import pytest

from app.extensions import db
from app.models import Permission, Role
from app.models.ra import KIND_INPUTS, NOT_APPLICABLE, RaAssessment, RaLocation
from app.services.ra.calculator import (
    hazard_issues,
    hazard_warnings,
    rate_hazard,
    risk_level,
    summarise,
)
from tests.conftest import ALAN, RINA, make_user, sign_in
from tests.ra.ra_seed import (
    ADDRESS,
    BRANCH_ADDRESS,
    BRANCH_SEED,
    SEED,
    approve_location,
    config_from_seed,
    seed_ra_formula,
)
from tests.ra.test_ra_api import ASSESSMENTS, create, heat_map_cells, team, user_id

CONFIG = config_from_seed("branch")
NA = NOT_APPLICABLE
LOCATIONS = "/api/ra/locations"
BRANCH = {
    **BRANCH_ADDRESS,
    "kind": "branch",
    "name": "KCP Bogor Pajajaran",
    "region": "Region Jabar",
}

# Rating Code sheet of the Cabang workbook: "probability,impact" -> Green / Amber / Red, as rows
# of probability 1-5 and columns of impact 1-5.
MATRIX = {
    1: ["Low", "Low", "Low", "Medium", "Medium"],
    2: ["Low", "Low", "Medium", "Medium", "Medium"],
    3: ["Medium", "Medium", "Medium", "Medium", "High"],
    4: ["Medium", "Medium", "High", "High", "High"],
    5: ["Medium", "High", "High", "High", "High"],
}


def branch_inputs(historical, probability, *impacts):
    names = KIND_INPUTS["branch"]
    return dict(zip(names, (historical, probability, *impacts), strict=True))


@pytest.fixture
def ra(signed_in):
    """Signed in as Alan, with both the HO and the branch formula seeded."""
    seed_ra_formula()
    seed_ra_formula("branch")
    return signed_in


def create_branch(client, **fields):
    response = client.post(LOCATIONS, json={**BRANCH, **fields})
    assert response.status_code == 201, response.json
    return approve_location(response.json)


# --- Calculator -------------------------------------------------------------------------------


def test_seed_matches_the_branch_workbook():
    assert BRANCH_SEED["version"]["kind"] == "branch"
    assert [h["code"] for h in BRANCH_SEED["hazards"]] == [h["code"] for h in SEED["hazards"]]
    short = {h["no"]: h["short_name"] for h in BRANCH_SEED["hazards"]}
    assert (short[3], short[15], short[28]) == ("Gempabumi", "Anacaman/ Ledakan Bom", "Hacker")
    assert BRANCH_SEED["guides"] == SEED["guides"]


@pytest.mark.parametrize("probability", range(1, 6))
@pytest.mark.parametrize("impact", range(1, 6))
def test_every_branch_matrix_cell(probability, impact):
    assert risk_level(CONFIG.matrix, probability, impact) == MATRIX[probability][impact - 1]


def test_branch_hazard_is_one_residual_risk():
    # J = MAX(historical, probability); O = MAX of the four impacts after mitigation.
    result = rate_hazard(branch_inputs(2, 5, 1, 2, NA, 1), CONFIG.matrix, "branch")
    assert (result.residual_probability, result.residual_impact) == (5, 2)
    assert result.residual_level == "High"  # Medium on the HO matrix
    assert (result.gross_probability, result.gross_impact, result.gross_level) == (None,) * 3
    assert result.is_rated


def test_branch_not_applicable_and_blank():
    not_applicable = rate_hazard(branch_inputs(NA, NA, NA, NA, NA, NA), CONFIG.matrix, "branch")
    assert not_applicable.residual_level is None
    assert not_applicable.is_rated

    blank = rate_hazard(branch_inputs(1, None, 1, 1, 1, 1), CONFIG.matrix, "branch")
    assert blank.residual_probability is None
    assert not blank.is_rated


def test_branch_issues():
    inputs = branch_inputs(1, 1, 1, 1, 1, 1)
    result = rate_hazard(inputs, CONFIG.matrix, "branch")
    # BCM's rule (Dec 2026): a risk with a probability or impact of 1 needs no existing
    # mitigation; 2 x 2 does.
    assert hazard_issues(inputs, {}, result, "branch") == []
    both_two = branch_inputs(2, 2, 2, 2, 2, 2)
    result = rate_hazard(both_two, CONFIG.matrix, "branch")
    assert [i.field for i in hazard_issues(both_two, {}, result, "branch")] == ["mitigation"]

    high = branch_inputs(3, 1, 5, 1, 1, 1)
    result = rate_hazard(high, CONFIG.matrix, "branch")
    # A High risk needs no action plan (it is optional).
    assert result.residual_level == "High"
    assert hazard_issues(high, {"mitigation": "APAR"}, result, "branch") == []

    partial = branch_inputs(None, 2, NA, NA, NA, NA)
    result = rate_hazard(partial, CONFIG.matrix, "branch")
    fields = [i.field for i in hazard_issues(partial, {}, result, "branch")]
    assert fields == ["historical"]
    assert hazard_warnings(result) == []


def test_branch_summary_has_only_the_residual_risk():
    results = {
        "H01": rate_hazard(branch_inputs(1, 1, 3, 1, 1, 1), CONFIG.matrix, "branch"),
        "H03": rate_hazard(branch_inputs(3, 2, 2, 3, 1, 2), CONFIG.matrix, "branch"),
    }
    summary = summarise(CONFIG, results, {})
    assert set(summary.counts) == set(summary.heat_maps) == {"residual"}
    assert summary.counts["residual"] == {
        "Low": 1, "Medium": 1, "High": 0, "not_applicable": 0, "unrated": 31,
    }  # fmt: skip
    assert summary.heat_maps["residual"] == {(1, 3): ["H01"], (3, 3): ["H03"]}
    assert summary.highest_gross_level is None
    assert summary.highest_residual_level == "Medium"


# --- API --------------------------------------------------------------------------------------


def test_branch_formula(ra):
    formula = ra.get("/api/ra/formula?kind=branch").json
    assert (formula["code"], formula["kind"]) == ("branch-2025-r4", "branch")
    assert formula["inputs"] == list(KIND_INPUTS["branch"])
    # The building approver signs first, and only an RA of a new branch waiting for approval.
    assert formula["signoff_roles"] == [
        "building_approval",
        "prepared_by",
        "approved_by",
        "reviewed_by",
    ]
    assert formula["categories"][0]["hazards"][2]["short_name"] == "Gempabumi"
    assert formula["matrix"][1] == {"probability": 5, "impact": 2, "level": "High"}
    assert "HIGH" in formula["risk_summary_note_en"]

    head_office = ra.get("/api/ra/formula").json
    assert head_office["kind"] == "head_office"
    assert len(head_office["signoff_roles"]) == 5  # with the building approver
    assert ra.get("/api/ra/formula?kind=region").status_code == 422


def test_branch_formula_missing(signed_in):
    seed_ra_formula()
    assert signed_in.get("/api/ra/formula?kind=branch").status_code == 503


def test_branch_locations_are_a_separate_register(ra):
    branch = create_branch(ra, name="Griya Niaga 2")
    assert (branch["kind"], branch["region"]) == ("branch", "Region Jabar")
    # The same name is fine in the other register, not twice in one.
    ho = ra.post(LOCATIONS, json={**ADDRESS, "name": "Griya Niaga 2"})
    assert ho.status_code == 201
    assert ho.json["kind"] == "head_office"
    again = ra.post(LOCATIONS, json={**BRANCH, "name": "griya niaga 2"})
    assert again.json["details"] == {"name": "A branch with this name already exists."}

    assert [r["id"] for r in ra.get(f"{LOCATIONS}?kind=branch").json["items"]] == [branch["id"]]
    assert [r["id"] for r in ra.get(LOCATIONS).json["items"]] == [ho.json["id"]]
    assert ra.get(f"{LOCATIONS}?kind=branch&q=jabar").json["items"][0]["id"] == branch["id"]


def test_one_register_of_buildings_and_branches(ra):
    """`kind=all` lists both kinds, by name; region and status filter; `page` pages it."""
    bogor = create_branch(ra, name="KCP Bogor Pajajaran")
    bandung = create_branch(ra, name="KC Bandung Asia Afrika", region="Region Jawa Barat")
    griya = ra.post(LOCATIONS, json={**ADDRESS, "name": "Griya CIMB Niaga 2"}).json
    graha = ra.post(LOCATIONS, json={**ADDRESS, "name": "Graha CIMB Niaga"}).json
    ra.put(f"{LOCATIONS}/{graha['id']}", json={"is_active": False})

    rows = ra.get(f"{LOCATIONS}?kind=all").json["items"]
    assert [(row["name"], row["kind"]) for row in rows] == [
        ("Graha CIMB Niaga", "head_office"),
        ("Griya CIMB Niaga 2", "head_office"),
        ("KC Bandung Asia Afrika", "branch"),
        ("KCP Bogor Pajajaran", "branch"),
    ]
    region = ra.get(f"{LOCATIONS}?kind=all&region=Region Jabar").json["items"]
    assert [row["id"] for row in region] == [bogor["id"]]
    active = ra.get(f"{LOCATIONS}?kind=all&active=true").json["items"]
    assert graha["id"] not in [row["id"] for row in active]
    inactive = ra.get(f"{LOCATIONS}?kind=all&active=false").json["items"]
    assert [row["id"] for row in inactive] == [graha["id"]]

    page = ra.get(f"{LOCATIONS}?kind=all&page=2&per_page=3").json
    assert (page["page"], page["per_page"], page["total"], page["pages"]) == (2, 3, 4, 2)
    assert [row["id"] for row in page["items"]] == [bogor["id"]]
    assert ra.get(f"{LOCATIONS}?kind=branch&page=1").json["total"] == 2
    assert bandung["id"] in [r["id"] for r in ra.get(f"{LOCATIONS}?kind=branch").json["items"]]
    assert griya["id"] in [r["id"] for r in ra.get(LOCATIONS).json["items"]]  # default: HO
    assert ra.get(f"{LOCATIONS}?kind=shop").status_code == 422


def test_buildings_filter_by_province(ra):
    """The Buildings register filters by province; the provinces come from the buildings."""
    ra.post(LOCATIONS, json={**ADDRESS, "name": "Menara Sudirman"})
    create_branch(ra, name="KC Bandung", province="Jawa Barat", city="Bandung")
    assert ra.get(f"{LOCATIONS}/provinces").json["items"] == ["DKI Jakarta", "Jawa Barat"]
    assert ra.get(f"{LOCATIONS}/provinces?kind=branch").json["items"] == ["Jawa Barat"]
    rows = ra.get(f"{LOCATIONS}?kind=all&province=Jawa Barat&page=1").json["items"]
    assert [row["name"] for row in rows] == ["KC Bandung"]


def test_building_data_entry_needs_the_full_address(ra):
    """Every field of Building Data Entry is required; the region is no longer asked for."""
    missing = ra.post(LOCATIONS, json={"kind": "branch", "name": "KCP Bogor"}).json["details"]
    assert set(missing) == {"address", "province", "city", "district", "zip_code"}
    blank = ra.post(LOCATIONS, json={**ADDRESS, "name": "KCP Bogor", "city": " "})
    assert "city" in blank.json["details"]
    branch = ra.post(LOCATIONS, json={**BRANCH_ADDRESS, "kind": "branch", "name": "KCP Bogor"})
    assert branch.status_code == 201 and branch.json["region"] is None
    # An edit can't clear a field either.
    url = f"{LOCATIONS}/{branch.json['id']}"
    assert "zip_code" in ra.put(url, json={"zip_code": ""}).json["details"]


def test_branches_have_the_lcp_profile_too(ra):
    """Occupants, recovery team and call tree are kept for branches as for buildings."""
    branch = create_branch(ra)
    url = f"{LOCATIONS}/{branch['id']}"
    occupants = ra.put(
        f"{url}/occupants", json={"occupants": [{"unit_name": "Teller", "employee_count": 6}]}
    )
    assert occupants.status_code == 200
    assert occupants.json["occupant_summary"]["employees"] == 6
    team = ra.put(
        f"{url}/recovery-team",
        json={
            "members": [
                {"team": "location_recovery_team", "name": "Bayu", "role": "BOSM", "mobile": "0811"}
            ]
        },
    )
    assert team.json["recovery_team"][0]["name"] == "Bayu"
    entry = {
        "level": 1,
        "caller": "BM",
        "contact_name": "Sari",
        "division": "Ops",
        "mobile": "0812",
    }
    tree = ra.put(f"{url}/call-tree", json={"entries": [entry]})
    assert tree.json["call_tree"][0]["contact_name"] == "Sari"


def test_branch_contacts(ra):
    branch = create_branch(ra)
    contacts = {
        "contacts": [
            {"kind": "police", "name": "Polsek Bogor Tengah", "phone": "110", "address": "Bogor"}
        ]
    }
    response = ra.put(f"{LOCATIONS}/{branch['id']}/contacts", json=contacts)
    assert response.status_code == 200
    assert response.json["contacts"][0]["name"] == "Polsek Bogor Tengah"


def test_branch_assessment(ra):
    branch = create_branch(ra)
    assessment = create(ra, location_id=branch["id"])
    assert assessment["kind"] == "branch"
    assert assessment["formula_version"] == "branch-2025-r4"
    assert assessment["ref_no"] == "RAB-2025-0001"
    assert set(assessment["summary"]["heat_maps"]) == {"residual"}
    # The HO register numbers its own assessments.
    ho = ra.post(LOCATIONS, json={**ADDRESS, "name": "Menara"}).json
    assert create(ra, location_id=ho["id"])["ref_no"] == "RA-2025-0001"

    url = f"{ASSESSMENTS}/{assessment['id']}"
    ratings = {
        "ratings": [
            {"code": "H03", **branch_inputs(3, 2, 2, 3, 1, 2), "mitigation": "Jalur evakuasi"},
            {"code": "H28", **branch_inputs(2, 5, 1, 2, "N/A", 1), "mitigation": "Firewall"},
            {"code": "H06", **branch_inputs(3, 1, 1, 1, 1, 1)},
        ]
    }
    saved = ra.put(f"{url}/ratings", json=ratings)
    assert saved.status_code == 200, saved.json
    rows = {row["code"]: row for row in saved.json["ratings"]}
    assert set(rows["H03"]) >= set(KIND_INPUTS["branch"])
    assert "monetary" not in rows["H03"]
    assert "residual_probability" not in rows["H03"]
    assert rows["H03"]["result"]["residual_level"] == "Medium"
    h28 = rows["H28"]["result"]
    assert (h28["residual_probability"], h28["residual_impact"]) == (5, 2)
    assert (h28["residual_level"], h28["gross_level"], h28["is_rated"]) == ("High", None, True)
    assert rows["H28"]["issues"] == []
    # H06 has an impact of 1: no existing mitigation needed (BCM's rule, Dec 2026).
    assert rows["H06"]["issues"] == []

    summary = saved.json["summary"]
    assert heat_map_cells(summary["heat_maps"]["residual"]) == {
        (5, 2): ["H28"], (3, 3): ["H03"], (3, 1): ["H06"],
    }  # fmt: skip
    assert summary["counts"]["residual"]["High"] == 1
    assert summary["highest_residual_level"] == "High"

    listed = ra.get(f"{ASSESSMENTS}?kind=branch").json
    assert [row["id"] for row in listed["items"]] == [assessment["id"]]
    assert listed["items"][0]["location"]["region"] == "Region Jabar"
    assert listed["items"][0]["highest_residual_level"] == "High"
    assert assessment["id"] not in [row["id"] for row in ra.get(ASSESSMENTS).json["items"]]


def test_branch_ratings_reject_head_office_inputs(ra):
    assessment = create(ra, location_id=create_branch(ra)["id"])
    url = f"{ASSESSMENTS}/{assessment['id']}/ratings"
    body = {"ratings": [{"code": "H01", "monetary": 2, "residual_probability": 1}]}
    response = ra.put(url, json=body)
    assert response.status_code == 422
    assert set(response.json["details"]) == {
        "ratings.H01.monetary",
        "ratings.H01.residual_probability",
    }


def test_branch_signoff_roles(ra):
    branch = create(ra, location_id=create_branch(ra)["id"])
    url = f"{ASSESSMENTS}/{branch['id']}"
    alan = user_id(ALAN)
    # The BOSM (the LIC: whoever makes the RA) prepares and the NRSOH (LICOM) reviews; the
    # branch manager is picked.
    saved = ra.put(url, json={"signoffs": [{"role": "approved_by", "signer_id": alan}]})
    assert saved.status_code == 200
    signers = {row["role"]: row["name"] for row in saved.json["signoffs"]}
    assert signers == {
        "prepared_by": ALAN["name"],
        "approved_by": ALAN["name"],
        "reviewed_by": "Sari Dewi",
    }
    wrong = ra.put(url, json={"signoffs": [{"role": "acknowledged_by_bcm", "signer_id": alan}]})
    assert wrong.json["details"] == {
        "signoffs.acknowledged_by_bcm": "Not a sign-off step of this assessment."
    }

    ho = create(ra, location_id=ra.post(LOCATIONS, json={**ADDRESS, "name": "Menara"}).json["id"])
    wrong = ra.put(f"{ASSESSMENTS}/{ho['id']}", json={"signoffs": [{"role": "approved_by"}]})
    assert wrong.status_code == 422


def test_branch_copy_from_previous_cycle(ra):
    branch = create_branch(ra)
    first = create(ra, location_id=branch["id"])
    url = f"{ASSESSMENTS}/{first['id']}/ratings"
    ra.put(url, json={"ratings": [{"code": "H01", **branch_inputs(1, 2, 1, 1, 1, 1)}]})
    second = create(
        ra,
        location_id=branch["id"],
        period_year=2026,
        assessment_date="2026-03-01",
        copy_from_id=first["id"],
    )
    assert second["ref_no"] == "RAB-2026-0001"
    assert second["lic_name"] == ALAN["name"]
    assert second["ratings"][0]["probability"] == 2


def test_branch_calculate(ra):
    body = {"ratings": [{"code": "H28", **branch_inputs(2, 5, 1, 2, "N/A", 1)}]}
    result = ra.post("/api/ra/calculate?kind=branch", json=body).json["results"]["H28"]
    assert result["result"]["residual_level"] == "High"
    ho = ra.post("/api/ra/calculate?kind=branch", json={"ratings": [{"code": "H01", "human": 1}]})
    assert ho.status_code == 422


def test_assessment_needs_the_formula_of_its_kind(signed_in):
    seed_ra_formula()
    branch = signed_in.post(LOCATIONS, json=BRANCH).json
    body = {"location_id": branch["id"], "period_year": 2025, "assessment_date": "2025-03-10"}
    assert signed_in.post(ASSESSMENTS, json={**body, **team()}).status_code == 503


def test_ra_and_ra_branch_are_granted_separately(ra):
    """An RA Branch user (ra_branch.*) works on branches only; head office RAs stay closed, and
    head office buildings only read through the Location module (sites.access)."""
    head_office = create(ra)
    branch = approve_location(ra.post(LOCATIONS, json=BRANCH).json)

    sign_in(ra, RINA, roles=["ra_branch_user"])
    menu = [node["code"] for node in ra.get("/api/me/menu").json["items"]]
    assert "ra_branch" in menu and "locations" in menu and "ra" not in menu

    # Head office: closed, whatever the route.
    assert ra.get(f"{ASSESSMENTS}/{head_office['id']}").status_code == 403
    assert ra.get(f"{ASSESSMENTS}?kind=head_office").status_code == 403
    assert ra.get("/api/ra/monitoring/register?kind=head_office").status_code == 403
    assert ra.get("/api/ra/approvals/inbox?kind=head_office").status_code == 403
    assert ra.post(LOCATIONS, json={**ADDRESS, "name": "Menara X"}).status_code == 403
    # The Location module has its own permission (every default role holds it): the head
    # office building reads there, but stays read-only.
    assert ra.get(f"{LOCATIONS}/{head_office['location']['id']}").status_code == 200
    listed = ra.get(f"{LOCATIONS}?kind=all&page=1").json["items"]
    assert {row["id"] for row in listed} == {head_office["location"]["id"], branch["id"]}

    # Branches: open.
    assert ra.get(f"{ASSESSMENTS}?kind=branch").status_code == 200
    assert ra.get("/api/ra/monitoring/register?kind=branch").status_code == 200
    assert ra.get(f"{LOCATIONS}/{branch['id']}").status_code == 200
    assert ra.get("/api/ra/map").status_code == 200

    # Without sites.access, RA Branch access still reads its branches (the RA pages link
    # there) but not head office buildings, and the Location menu is gone.
    role = db.session.scalars(db.select(Role).filter_by(code="ra_branch_user")).one()
    role.permissions = [perm for perm in role.permissions if perm.code != "sites.access"]
    db.session.commit()
    sign_in(ra, RINA, roles=["ra_branch_user"])
    assert "locations" not in [node["code"] for node in ra.get("/api/me/menu").json["items"]]
    assert ra.get(f"{LOCATIONS}/{head_office['location']['id']}").status_code == 403
    listed = ra.get(f"{LOCATIONS}?kind=all&page=1").json["items"]
    assert [row["id"] for row in listed] == [branch["id"]]
    assert ra.get(f"{LOCATIONS}/{branch['id']}").status_code == 200

    # The branch's team and signers need RA Branch access.
    sign_in(ra, ALAN, roles=["bcm_admin"])
    hq_only = user_id({"email": "hq@example.co.id", "name": "HQ Only"})
    make_user({"email": "hq@example.co.id", "name": "HQ Only"}, roles=["ra_hq_user"])
    body = {"location_id": branch["id"], "period_year": 2025, "assessment_date": "2025-03-10"}
    refused = ra.post(ASSESSMENTS, json={**body, **team(), "licom_user_id": hq_only})
    assert refused.status_code == 422
    assert refused.json["details"]["licom_user_id"] == "Choose a user with RA Branch access."


def test_the_location_module_has_its_own_permission(ra):
    """sites.access opens the Location module read-only to anyone, without RA access."""
    head_office = create(ra)
    branch = approve_location(ra.post(LOCATIONS, json=BRANCH).json)
    codes = ("scca.access", "sites.access")
    role = Role(code="scca_and_location", name="SCCA and Location", description="")
    role.permissions = list(
        db.session.scalars(db.select(Permission).where(Permission.code.in_(codes)))
    )
    db.session.add(role)
    db.session.commit()

    sign_in(ra, RINA, roles=["scca_and_location"])
    menu = {node["code"]: node for node in ra.get("/api/me/menu").json["items"]}
    assert "locations" in menu and "ra" not in menu and "ra_branch" not in menu
    sites = {child["code"]: child for child in menu["locations"]["children"]}
    assert [child["route"] for child in sites.values()] == ["/sites/map", None, None]
    # Disaster and Incident are under Sites, opened by the same permission.
    for group, path in (("disaster", "/disasters"), ("incident", "/incidents")):
        routes = [child["route"] for child in sites[group]["children"]]
        assert routes == [f"{path}/monitoring", path, f"{path}/approval", f"{path}/guidebook"]
    # Every building and branch, the map, incidents and the guidebook read.
    listed = ra.get(f"{LOCATIONS}?kind=all&page=1").json["items"]
    assert {row["id"] for row in listed} == {head_office["location"]["id"], branch["id"]}
    for path in (
        f"{LOCATIONS}/{head_office['location']['id']}",
        f"{LOCATIONS}/{branch['id']}",
        f"{LOCATIONS}/provinces",
        "/api/ra/map",
        "/api/ra/map-settings",
        "/api/ra/crises",
        "/api/ra/playbook",
        "/api/ra/building-types",
        "/api/ra/regions",
    ):
        assert ra.get(path).status_code == 200, path
    # Nothing else: no RA, no editing.
    assert ra.get(f"{ASSESSMENTS}/{head_office['id']}").status_code == 403
    assert ra.get(f"{ASSESSMENTS}?kind=head_office").status_code == 403
    assert ra.post(LOCATIONS, json={**ADDRESS, "name": "Menara X"}).status_code == 403
    assert ra.put(f"{LOCATIONS}/{branch['id']}", json={"name": "KCP X"}).status_code == 403


def test_buildings_get_a_permanent_id_per_kind(ra):
    """HO-0001… for head office buildings, BR-0001… for branches; never reused."""
    first = ra.post(LOCATIONS, json={**ADDRESS, "name": "Menara A"}).json
    second = ra.post(LOCATIONS, json={**ADDRESS, "name": "Menara B"}).json
    branch = ra.post(LOCATIONS, json=BRANCH).json
    assert (first["code"], second["code"], branch["code"]) == (
        "HO-0001",
        "HO-0002",
        "BR-0001",
    )
    # A deleted building's ID is not given again.
    assert ra.delete(f"{LOCATIONS}/{second['id']}").status_code == 204
    third = ra.post(LOCATIONS, json={**ADDRESS, "name": "Menara C"}).json
    assert third["code"] == "HO-0003"
    # Search finds a building by its ID.
    found = ra.get(f"{LOCATIONS}?kind=all&q=BR-0001&page=1").json["items"]
    assert [row["name"] for row in found] == [BRANCH["name"]]


def test_deleted_buildings_are_kept_but_hidden(ra):
    """Soft delete: hidden from the register, the map and the pickers; the name can be used
    again, the ID never; the audit log keeps who deleted it."""
    from app.models import AuditEvent

    first = approve_location(ra.post(LOCATIONS, json={**ADDRESS, "name": "Menara A"}).json)
    assert ra.delete(f"{LOCATIONS}/{first['id']}").status_code == 204
    assert ra.get(f"{LOCATIONS}/{first['id']}").status_code == 404
    assert ra.get(f"{LOCATIONS}?kind=all&page=1").json["items"] == []
    assert ra.get(f"{LOCATIONS}?kind=head_office").json["items"] == []
    assert ra.get("/api/ra/map").json["places"] == []
    again = ra.post(LOCATIONS, json={**ADDRESS, "name": "Menara A"})
    assert again.status_code == 201
    assert (first["code"], again.json["code"]) == ("HO-0001", "HO-0002")
    audit = db.session.scalars(db.select(AuditEvent).filter_by(event="ra.building_deleted")).one()
    assert audit.detail["code"] == "HO-0001"


def test_the_register_sorts_by_a_column(ra):
    """Newest change first by default; `sort` and `dir` pick another column."""
    for name in ("Menara B", "Menara A", "Menara C"):
        ra.post(LOCATIONS, json={**ADDRESS, "name": name})
    db.session.execute(
        db.update(RaLocation)
        .where(RaLocation.name == "Menara A")
        .values(updated_at=datetime(2030, 1, 1))
    )
    db.session.commit()

    def names(query=""):
        return [row["name"] for row in ra.get(f"{LOCATIONS}?kind=all&page=1{query}").json["items"]]

    assert names()[0] == "Menara A"
    assert names("&sort=name&dir=asc") == ["Menara A", "Menara B", "Menara C"]
    assert names("&sort=name&dir=desc") == ["Menara C", "Menara B", "Menara A"]
    assert names("&sort=code&dir=asc") == ["Menara B", "Menara A", "Menara C"]
    # The pickers (no page) stay in name order.
    picked = ra.get(f"{LOCATIONS}?kind=head_office").json["items"]
    assert [row["name"] for row in picked] == ["Menara A", "Menara B", "Menara C"]


def test_a_building_says_which_ra_is_final(ra):
    """The pickers know whether a building has a final RA (Annual review renews it) or any RA
    (then it isn't a new building)."""
    location = approve_location(ra.post(LOCATIONS, json={**ADDRESS, "name": "Menara F"}).json)
    item = ra.get(f"{LOCATIONS}?kind=head_office").json["items"][0]
    assert (item["assessment_count"], item["final_assessment"]) == (0, None)
    draft = create(ra, location_id=location["id"])
    item = ra.get(f"{LOCATIONS}?kind=head_office").json["items"][0]
    assert item["latest_assessment"]["id"] == draft["id"] and item["final_assessment"] is None
    db.session.get(RaAssessment, draft["id"]).status = "approved"
    db.session.commit()
    item = ra.get(f"{LOCATIONS}?kind=head_office").json["items"][0]
    assert item["final_assessment"]["ref_no"] == draft["ref_no"]


def test_a_structural_change_can_follow_a_final_ra_in_the_same_period(ra):
    """One RA per building per period, except a Structural change once that RA is final."""
    location = approve_location(ra.post(LOCATIONS, json={**ADDRESS, "name": "Menara S"}).json)
    first = create(ra, location_id=location["id"], period_year=2026, assessment_date="2026-03-01")
    body = {
        "location_id": location["id"],
        "period_year": 2026,
        "assessment_date": "2026-08-01",
        **team(),
    }
    structural = {**body, "reason": "structural_change", "due_date": "2027-02-01"}
    # The period's RA is still a draft: neither another RA nor a structural change (as SCCA's
    # rule: they follow a final RA while no other RA is open).
    assert ra.post(ASSESSMENTS, json={**body, "reason": "annual_review"}).json["details"] == {
        "location_id": "Menara S has no final RA yet."
    }
    waiting = ra.post(ASSESSMENTS, json=structural)
    assert waiting.json["details"] == {"location_id": "Menara S has no final RA yet."}
    db.session.get(RaAssessment, first["id"]).status = "approved"
    db.session.commit()
    made = ra.post(ASSESSMENTS, json=structural)
    assert made.status_code == 201, made.json
    assert (made.json["period_year"], made.json["reason"]) == (2026, "structural_change")
    assert made.json["ref_no"] != first["ref_no"]
    # It stays a structural change: another reason would make it a second RA of the period.
    url = f"{ASSESSMENTS}/{made.json['id']}"
    assert ra.put(url, json={"reason": "annual_review"}).json["details"] == {
        "period_year": "This location already has an assessment for 2026."
    }
