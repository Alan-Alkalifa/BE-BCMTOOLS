"""The location map, crisis events and the crisis playbook."""

import pytest

from app.extensions import db
from app.models import AuditEvent
from app.models.ra import RaCrisisEvent
from app.services.ra import approvals
from app.services.ra.crisis import distance_m
from tests.conftest import ALAN, RINA, sign_in
from tests.ra.ra_seed import PLAYBOOK, sample_ratings_body, seed_playbook, seed_ra_formula
from tests.ra.test_ra_api import create, create_location

CRISES = "/api/ra/crises"
# Griya CIMB Niaga 2 (Bintaro), a branch 2 km away, one 9 km away and one in Bandung.
GRIYA = (-6.271633, 106.719358)
NEAR = (-6.2716, 106.7375)
MID = (-6.2350, 106.7950)
BANDUNG = (-6.9175, 107.6191)


@pytest.fixture
def ra(signed_in):
    seed_ra_formula()
    seed_ra_formula("branch")
    seed_playbook()
    sign_in(signed_in, ALAN, roles=("bcm_admin",))
    return signed_in


def pinned(client, name, point, kind="head_office", **fields):
    extra = {"region": "Jabodetabek"} if kind == "branch" else {}
    return create_location(
        client, name=name, kind=kind, latitude=point[0], longitude=point[1], **extra, **fields
    )


@pytest.fixture
def places(ra):
    return {
        "griya": pinned(ra, "Griya CIMB Niaga 2", GRIYA),
        "near": pinned(ra, "KCP Bintaro", NEAR, kind="branch"),
        "mid": pinned(ra, "KC Kebayoran", MID, kind="branch"),
        "bandung": pinned(ra, "KC Bandung", BANDUNG, kind="branch"),
        "unpinned": create_location(ra, name="Menara Sentraya"),
    }


def declare(client, approved=True, **fields):
    """Declared by Alan; approved by Rina (someone else) unless `approved` is False."""
    response = client.post(CRISES, json={"hazard_code": "H01", **fields})
    assert response.status_code == 201, response.json
    assert response.json["status"] == "pending"
    if not approved:
        return response.json
    sign_in(client, RINA, roles=("bcm_management",))
    decided = client.post(f"{CRISES}/{response.json['id']}/approve", json={})
    assert decided.status_code == 200, decided.json
    sign_in(client, ALAN, roles=("bcm_admin",))
    return decided.json


def test_distance_is_great_circle():
    assert distance_m(*GRIYA, *GRIYA) == 0
    assert distance_m(-6.2088, 106.8456, *BANDUNG) == pytest.approx(116_000, rel=0.02)


def test_map_lists_pinned_buildings_and_branches(ra, places):
    data = ra.get("/api/ra/map").json
    assert {(p["name"], p["kind"]) for p in data["places"]} == {
        ("Griya CIMB Niaga 2", "head_office"),
        ("KCP Bintaro", "branch"),
        ("KC Kebayoran", "branch"),
        ("KC Bandung", "branch"),
    }
    assert data["unpinned"] == {"head_office": 1, "branch": 0}
    assert data["crises"] == [] and data["can_declare"] is True
    griya = next(p for p in data["places"] if p["name"] == "Griya CIMB Niaga 2")
    assert griya["latest"] is None

    assessment = create(ra, location_id=places["griya"]["id"])
    griya = next(p for p in ra.get("/api/ra/map").json["places"] if p["id"] == griya["id"])
    assert griya["latest"]["ref_no"] == assessment["ref_no"]


def test_map_says_where_each_places_approval_stands(ra, places):
    """A new building waiting for approval is on the map too, marked as such; so are a
    deactivation waiting and a rejected building."""
    from tests.ra.ra_seed import ADDRESS

    body = {**ADDRESS, "name": "Menara Baru", "latitude": MID[0], "longitude": MID[1]}
    waiting = ra.post("/api/ra/locations", json=body)
    assert waiting.status_code == 201
    on_map = {p["name"]: p["approval"] for p in ra.get("/api/ra/map").json["places"]}
    assert on_map["Menara Baru"] == {"status": "pending", "action": "register"}
    assert on_map["Griya CIMB Niaga 2"] == {"status": "approved", "action": None}

    deactivate = ra.put(f"/api/ra/locations/{places['near']['id']}", json={"is_active": False})
    assert deactivate.status_code == 200
    on_map = {p["name"]: p["approval"] for p in ra.get("/api/ra/map").json["places"]}
    assert on_map["KCP Bintaro"] == {"status": "pending", "action": "deactivate"}


def test_inactive_waiting_and_rejected_places_are_on_the_map_but_not_affected(ra, places):
    """Only places in service (active and approved, or a deactivation waiting) count for an
    incident; inactive ones, new ones waiting for approval and rejected ones are still on the
    map, marked as not in service."""
    from tests.ra.ra_seed import ADDRESS

    def new(name, point):
        body = {**ADDRESS, "name": name, "latitude": point[0], "longitude": point[1]}
        response = ra.post("/api/ra/locations", json=body)
        assert response.status_code == 201, response.json
        return response.json

    new("Menara Baru", NEAR)  # waiting for approval
    rejected = new("Menara Ditolak", NEAR)
    assert (
        ra.post(f"/api/ra/locations/{rejected['id']}/reject", json={"note": "Duplicate."})
    ).status_code == 200
    mid = f"/api/ra/locations/{places['mid']['id']}"
    ra.put(mid, json={"is_active": False})
    assert ra.post(f"{mid}/approve", json={}).json["is_active"] is False
    near = f"/api/ra/locations/{places['near']['id']}"
    ra.put(near, json={"is_active": False})  # a deactivation waiting: still in service
    create_location(ra, name="Menara Lama", is_active=False)  # inactive, no pin

    data = ra.get("/api/ra/map").json
    state = {p["name"]: (p["is_active"], p["in_service"]) for p in data["places"]}
    assert state == {
        "Griya CIMB Niaga 2": (True, True),
        "KCP Bintaro": (True, True),
        "KC Kebayoran": (False, False),
        "KC Bandung": (True, True),
        "Menara Baru": (True, False),
        "Menara Ditolak": (True, False),
    }
    # Only places in service without a pin are listed as missing one.
    assert data["unpinned"] == {"head_office": 1, "branch": 0}

    crisis = declare(ra, latitude=GRIYA[0], longitude=GRIYA[1], radius_m=15_000)
    detail = ra.get(f"{CRISES}/{crisis['id']}").json
    affected = [row["location"]["name"] for row in detail["affected"]]
    assert affected == ["Griya CIMB Niaga 2", "KCP Bintaro"]
    on_map = ra.get("/api/ra/map").json["crises"][0]
    assert on_map["affected_count"] == 2


def test_declare_at_a_location_with_instructions(ra, places):
    assessment = create(ra, location_id=places["griya"]["id"])
    saved = ra.put(
        f"/api/ra/assessments/{assessment['id']}/ratings",
        json={"ratings": sample_ratings_body()},
    )
    assert saved.status_code == 200
    ra.put(
        f"/api/ra/locations/{places['griya']['id']}/contacts",
        json={
            "contacts": [
                {
                    "kind": "fire_brigade",
                    "name": "Damkar Tangsel",
                    "phone": "113",
                    "address": "Tangsel",
                }
            ]
        },
    )

    crisis = declare(
        ra, location_id=places["griya"]["id"], radius_m=5000, description="Kali Pesanggrahan"
    )
    assert crisis["ref_no"].startswith("DS-") and crisis["ref_no"].endswith("-0001")
    assert crisis["status"] == "open"
    assert (crisis["latitude"], crisis["longitude"]) == GRIYA
    assert crisis["hazard"]["short_name"] == "Banjir/ Banjir Bandang"
    assert crisis["playbook"]["reviewed"] is False
    assert crisis["playbook"]["steps"]["immediate"] == PLAYBOOK["H01"]["immediate"]
    assert [h["action"] for h in crisis["history"]] == ["declared", "approved"]
    assert crisis["decided_by"] == RINA["name"]

    affected = {row["location"]["name"]: row for row in crisis["affected"]}
    assert list(affected) == ["Griya CIMB Niaga 2", "KCP Bintaro"]
    assert crisis["affected_count"] == 2
    griya = affected["Griya CIMB Niaga 2"]
    assert griya["distance_m"] == 0
    rating = griya["assessment"]["rating"]
    flood = next(row for row in sample_ratings_body() if row["code"] == "H01")
    assert rating["mitigation"] == flood["mitigation"]
    assert rating["residual_level"] in ("Low", "Medium", "High")
    assert griya["contacts"][0]["name"] == "Damkar Tangsel"
    # Alternates are outside the 5 km area, nearest first.
    assert [a["location"]["name"] for a in griya["alternates"]] == ["KC Kebayoran", "KC Bandung"]
    assert affected["KCP Bintaro"]["assessment"] is None

    on_map = ra.get("/api/ra/map").json["crises"]
    assert [c["id"] for c in on_map] == [crisis["id"]]


def test_declare_at_coordinates(ra, places):
    crisis = declare(ra, latitude=MID[0], longitude=MID[1], radius_m=500, hazard_code="H19")
    assert crisis["location"] is None
    assert [row["location"]["name"] for row in crisis["affected"]] == ["KC Kebayoran"]


def test_declare_validation(ra, places):
    def errors(**body):
        response = ra.post(CRISES, json={"hazard_code": "H01", **body})
        assert response.status_code == 422
        return response.json["details"]

    assert "location_id" in errors()
    assert "location_id" in errors(location_id=places["unpinned"]["id"])
    assert "location_id" in errors(location_id=9999)
    assert "hazard_code" in errors(hazard_code="H99", location_id=places["griya"]["id"])
    assert errors(latitude=-6.2)  # without the longitude
    assert "radius_m" in errors(location_id=places["griya"]["id"], radius_m=10)


def test_update_close_reopen_and_history(ra, places):
    crisis = declare(ra, location_id=places["griya"]["id"])
    url = f"{CRISES}/{crisis['id']}"
    updated = ra.put(url, json={"radius_m": 10000, "note": "Water rising"}).json
    assert updated["history"][-1]["action"] == "updated"
    assert updated["history"][-1]["note"] == "Radius: 1 km → 10 km. Water rising"
    assert updated["affected_count"] == 3

    noted = ra.post(f"{url}/notes", json={"note": "Floor wardens evacuated level 1"}).json
    assert noted["history"][-1] == {**noted["history"][-1], "action": "note", "user": ALAN["name"]}

    closed = ra.post(f"{url}/close", json={"note": "Water receded"}).json
    assert closed["status"] == "closed" and closed["closing_note"] == "Water receded"
    assert ra.get("/api/ra/map").json["crises"] == []
    assert ra.put(url, json={"radius_m": 2000}).status_code == 422
    assert ra.post(f"{url}/close", json={}).status_code == 422

    reopened = ra.post(f"{url}/reopen", json={}).json
    assert reopened["status"] == "open" and reopened["closed_at"] is None
    assert [h["action"] for h in reopened["history"]] == [
        "declared",
        "approved",
        "updated",
        "note",
        "closed",
        "reopened",
    ]

    history = ra.get(f"{CRISES}?status=open").json
    assert history["total"] == 1
    assert ra.get(f"{CRISES}?status=closed").json["total"] == 0
    assert ra.get(f"{CRISES}?q=banjir").json["total"] == 1
    assert ra.get(f"{CRISES}?q=Griya").json["total"] == 1
    assert ra.get(f"{CRISES}?q=nothing").json["total"] == 0


def test_an_update_needs_its_message_and_works_while_pending(ra, places):
    """The update modal: the radius (or anything else) with the update itself, required. A
    pending incident can be updated too (its approver approves it as it stands); a rejected
    one can't."""
    sign_in(ra, ALAN, roles=("bcm_management",))
    crisis = declare(ra, approved=False, location_id=places["griya"]["id"])
    url = f"{CRISES}/{crisis['id']}"
    missing = ra.put(url, json={"radius_m": 10000})
    assert missing.status_code == 422
    assert missing.json["details"] == {
        "note": "Write the update: what is happening now, or why it changed."
    }
    assert ra.put(url, json={"radius_m": 10000, "note": "  "}).status_code == 422

    updated = ra.put(url, json={"radius_m": 10000, "note": "Aftershock felt in Bintaro."})
    assert updated.status_code == 200, updated.json
    assert updated.json["status"] == "pending" and updated.json["radius_m"] == 10000
    assert (
        updated.json["history"][-1]["note"] == "Radius: 1 km → 10 km. Aftershock felt in Bintaro."
    )
    # A message alone, nothing else changed, is an update too.
    same = ra.put(url, json={"radius_m": 10000, "note": "Still shaking."}).json
    assert same["history"][-1] == {
        **same["history"][-1],
        "action": "updated",
        "note": "Still shaking.",
    }

    sign_in(ra, RINA, roles=("bcm_management",))
    assert ra.post(f"{url}/reject", json={"note": "A drill."}).status_code == 200
    refused = ra.put(url, json={"radius_m": 2000, "note": "Bigger."})
    assert refused.json["details"] == {
        "status": "This disaster was rejected, so it can't be updated."
    }


def test_permissions(ra, places):
    crisis = declare(ra, location_id=places["griya"]["id"])
    url = f"{CRISES}/{crisis['id']}"

    point = {"latitude": -6.2, "longitude": 106.8}
    sign_in(ra, RINA, roles=("viewer",))
    assert ra.get("/api/ra/map").json["can_declare"] is False
    assert ra.post(CRISES, json={"hazard_code": "H01", **point}).status_code == 403
    # A BCM user declares (someone else approves), but doesn't update or close.
    sign_in(ra, RINA, roles=("bcm_user",))
    assert ra.get(url).json["can_manage"] is False
    assert ra.get("/api/ra/map").json["can_declare"] is True
    declared = ra.post(CRISES, json={"hazard_code": "H01", **point})
    assert declared.status_code == 201 and declared.json["status"] == "pending"
    assert ra.put(url, json={"radius_m": 2000}).status_code == 403
    assert ra.post(f"{url}/close", json={}).status_code == 403
    assert ra.post(f"{url}/notes", json={"note": "Seen from the branch"}).status_code == 200
    assert ra.delete(url).status_code == 403
    assert ra.put("/api/ra/playbook/H01", json={"steps": []}).status_code == 403

    sign_in(ra, RINA, roles=("bcm_management",))
    assert ra.post(f"{url}/close", json={}).status_code == 200
    assert ra.delete(url).status_code == 403

    sign_in(ra, RINA, roles=("bcm_admin",))
    assert ra.delete(url).status_code == 204
    assert ra.get(url).status_code == 404
    # Soft delete: kept in the database, hidden from the list and the map.
    row = db.session.get(RaCrisisEvent, crisis["id"])
    assert row.deleted_at is not None and row.deleted_by.email == RINA["email"]
    assert crisis["id"] not in [item["id"] for item in ra.get(CRISES).json["items"]]
    assert crisis["id"] not in [item["id"] for item in ra.get("/api/ra/map").json["crises"]]


def test_a_declared_incident_waits_for_someone_elses_approval(ra, places):
    # Alan, BCM management, declares; he can't approve it himself.
    sign_in(ra, ALAN, roles=("bcm_management",))
    crisis = declare(ra, approved=False, location_id=places["griya"]["id"])
    url = f"{CRISES}/{crisis['id']}"
    # On the map, flagged as pending; it can't be closed yet (updating it is tested above).
    assert [row["status"] for row in ra.get("/api/ra/map").json["crises"]] == ["pending"]
    closing = ra.post(f"{url}/close", json={})
    assert closing.json["details"]["status"].startswith("This disaster is waiting for approval")
    # Alan declared it: he can't approve it himself.
    assert crisis["approval_can"] == {"approve": False, "reject": False, "own": True}
    assert ra.post(f"{url}/approve", json={}).status_code == 403
    # Rina (BCM management) can; a BCM user can't.
    sign_in(ra, RINA, roles=("bcm_user",))
    assert ra.post(f"{url}/approve", json={}).status_code == 403
    sign_in(ra, RINA, roles=("bcm_management",))
    assert ra.get(url).json["approval_can"] == {"approve": True, "reject": True, "own": False}
    # The list carries it too, so the Incidents list can approve.
    listed = ra.get(f"{CRISES}?status=pending").json["items"][0]
    assert listed["approval_can"]["approve"] is True
    assert ra.post(f"{url}/reject", json={"note": " "}).status_code == 422
    rejected = ra.post(f"{url}/reject", json={"note": "A drill, not a flood."}).json
    assert rejected["status"] == "rejected" and rejected["decision_note"] == "A drill, not a flood."
    assert [h["action"] for h in rejected["history"]] == ["declared", "rejected"]
    assert ra.get("/api/ra/map").json["crises"] == []
    assert ra.get(f"{CRISES}?status=rejected").json["total"] == 1
    assert ra.post(f"{url}/approve", json={}).status_code == 409


def test_requires_sign_in(client):
    for method, path in (
        ("get", "/api/ra/map"),
        ("get", CRISES),
        ("post", CRISES),
        ("get", f"{CRISES}/1"),
        ("get", "/api/ra/playbook"),
    ):
        assert getattr(client, method)(path).status_code == 401


def test_playbook(ra):
    items = ra.get("/api/ra/playbook").json
    assert items["can_edit"] is True
    assert [item["code"] for item in items["items"]] == [f"H{n:02d}" for n in range(1, 34)]
    quake = items["items"][2]
    assert quake["short_name"] == "Gempa Bumi" and quake["category"]["code"] == "NAT"
    # Each hazard's type: Disaster › Guidebook and Incident › Guidebook show their own.
    types = {item["code"]: item["type"] for item in items["items"]}
    assert (types["H03"], types["H14"]) == ("disaster", "incident")
    assert quake["reviewed"] is False and quake["updated_by"] is None

    steps = [
        {"phase": "recover", "text": "Inspect the structure"},
        {"phase": "immediate", "text": "Drop, cover, hold on"},
        {"phase": "immediate", "text": "Evacuate by the stairs"},
    ]
    saved = ra.put("/api/ra/playbook/H03", json={"steps": steps}).json
    assert saved["reviewed"] is True and saved["updated_by"] == ALAN["name"]
    assert saved["steps"] == {
        "immediate": ["Drop, cover, hold on", "Evacuate by the stairs"],
        "stabilise": [],
        "recover": ["Inspect the structure"],
    }
    assert ra.put("/api/ra/playbook/H99", json={"steps": steps}).status_code == 422
    assert (
        ra.put("/api/ra/playbook/H03", json={"steps": [{"phase": "x", "text": "a"}]}).status_code
        == 422
    )


def test_bcm_admin_approves_an_incident_they_declared(ra, places):
    crisis = declare(ra, approved=False, location_id=places["griya"]["id"])
    assert crisis["approval_can"] == {"approve": True, "reject": True, "own": False}
    approved = ra.post(f"{CRISES}/{crisis['id']}/approve", json={}).json
    assert approved["status"] == "open" and approved["decided_by"] == ALAN["name"]


@pytest.fixture
def mails(monkeypatch):
    sent = []
    monkeypatch.setattr(
        approvals.mail,
        "send",
        lambda to, subject, html, **kw: sent.append({"subject": subject, "html": html}) or True,
    )
    return sent


def test_each_hazard_is_a_disaster_or_an_incident(ra, places, mails):
    # Natural disasters (H01-H09) are disasters, the rest incidents, until BCM changes it.
    types = ra.get("/api/ra/hazard-types").json
    by_code = {item["code"]: item for item in types["items"]}
    assert (by_code["H01"]["type"], by_code["H14"]["type"]) == ("disaster", "incident")
    assert by_code["H09"]["default_type"] == "disaster"
    assert types["updated_at"] is None and types["can_edit"] is True

    flood = declare(ra, hazard_code="H01", location_id=places["griya"]["id"])
    fire = declare(ra, approved=False, hazard_code="H14", location_id=places["griya"]["id"])
    assert (flood["type"], fire["type"]) == ("disaster", "incident")
    # Each type counts its own reference numbers: DS for disasters, IC for incidents.
    year = flood["ref_no"].split("-")[1]
    assert (flood["ref_no"], fire["ref_no"]) == (f"DS-{year}-0001", f"IC-{year}-0001")
    # The incident's approval email and link say incident.
    assert mails[-1]["subject"].startswith(f"Approve the incident: Incident {fire['ref_no']}")
    assert f"/incidents/{fire['id']}" in mails[-1]["html"]

    def refs(**query):
        return [row["ref_no"] for row in ra.get(CRISES, query_string=query).json["items"]]

    assert refs(type="disaster") == [flood["ref_no"]]
    assert refs(type="incident") == [fire["ref_no"]]
    assert refs(type="incident", status="pending") == [fire["ref_no"]]
    assert refs(type="disaster", decided="1") == [flood["ref_no"]]
    assert refs(type="incident", decided="1") == []

    # Declared from a menu, the hazard must be of its type; an update keeps the type.
    wrong = ra.post(
        CRISES,
        json={"hazard_code": "H14", "type": "disaster", "location_id": places["griya"]["id"]},
    )
    assert wrong.json["details"] == {"hazard_code": "Choose one of the disaster hazards."}
    moved = ra.put(f"{CRISES}/{flood['id']}", json={"hazard_code": "H14", "note": "Fire now."})
    assert moved.json["details"] == {"hazard_code": "Choose one of the disaster hazards."}
    assert (
        ra.put(
            f"{CRISES}/{flood['id']}", json={"hazard_code": "H02", "note": "Landslide."}
        ).status_code
        == 200
    )

    # BCM makes fire a disaster: the fire moves to the Disaster menu, and it is audited.
    saved = ra.put("/api/admin/sites-config/hazard-types", json={"types": {"H14": "disaster"}})
    assert saved.status_code == 200, saved.json
    assert saved.json["types"]["H14"] == "disaster"
    assert refs(type="incident") == []
    assert ra.get(f"{CRISES}/{fire['id']}").json["type"] == "disaster"
    event = db.session.scalars(
        db.select(AuditEvent).where(AuditEvent.event == "ra.hazard_types_updated")
    ).one()
    assert event.detail == {"changed": {"H14": {"from": "incident", "to": "disaster"}}}
    assert ra.get("/api/ra/hazard-types").json["updated_by"] is not None

    unknown = ra.put("/api/admin/sites-config/hazard-types", json={"types": {"H99": "incident"}})
    assert unknown.json["details"] == {"types": "Unknown hazard: H99."}
    sign_in(ra, RINA, roles=("bcm_management",))
    refused = ra.put("/api/admin/sites-config/hazard-types", json={"types": {"H14": "incident"}})
    assert refused.status_code == 403
    assert ra.get("/api/ra/hazard-types").json["can_edit"] is False


def test_an_incident_says_incident(ra, places):
    fire = declare(ra, hazard_code="H14", location_id=places["griya"]["id"])
    ra.post(f"{CRISES}/{fire['id']}/close", json={})
    closed = ra.put(f"{CRISES}/{fire['id']}", json={"radius_m": 2000, "note": "Bigger."})
    assert closed.json["details"] == {"status": "This incident is closed. Reopen it to change it."}


def test_monitoring_counts_the_crises_of_a_type(ra, places):
    year = ra.get("/api/ra/crises/monitoring").json["year"]
    declare(ra, hazard_code="H01", location_id=places["griya"]["id"], radius_m=3000)
    declare(ra, approved=False, hazard_code="H03", location_id=places["bandung"]["id"])
    declare(ra, hazard_code="H14", location_id=places["mid"]["id"])

    data = ra.get("/api/ra/crises/monitoring", query_string={"type": "disaster"}).json
    assert data["type"] == "disaster" and data["year"] == year and year in data["years"]
    assert data["counts"] == {
        "total": 2,
        "pending": 1,
        "open": 1,
        "closed": 0,
        "rejected": 0,
        "open_now": 1,
        "pending_now": 1,
    }
    # The open flood at Griya (3 km) reaches KCP Bintaro (2 km away) too.
    assert data["affected_now"] == 2
    assert sum(data["by_month"]) == 2
    rows = {row["code"]: row for row in data["by_hazard"]}
    assert set(rows) == {f"H0{n}" for n in range(1, 10)}
    assert (rows["H01"]["open"], rows["H03"]["pending"], rows["H05"]["total"]) == (1, 1, 0)
    assert rows["H01"]["hazard"]["short_name"]
    assert [row["hazard_code"] for row in data["active"]] == ["H03", "H01"] or [
        row["hazard_code"] for row in data["active"]
    ] == ["H01", "H03"]

    incidents = ra.get("/api/ra/crises/monitoring", query_string={"type": "incident"}).json
    assert incidents["counts"]["total"] == 1 and incidents["affected_now"] == 1
    assert {row["code"] for row in incidents["by_hazard"]} == {f"H{n}" for n in range(10, 34)}


def _role(code: str, codes: tuple[str, ...]) -> None:
    from app.models import Permission, Role

    role = Role(code=code, name=code, description="")
    role.permissions = list(
        db.session.scalars(db.select(Permission).where(Permission.code.in_(codes)))
    )
    db.session.add(role)
    db.session.commit()


def test_disasters_and_incidents_are_declared_with_their_own_permission(ra):
    """`sites.disaster.declare` declares disasters, `sites.incident.declare` incidents.
    Declaring alone doesn't update, close or reopen: that is `sites.disaster.update` /
    `sites.incident.update`. All four are in the Sites group."""
    point = {"latitude": -6.2, "longitude": 106.8}
    disaster = declare(ra, hazard_code="H01", **point)
    incident = declare(ra, hazard_code="H14", **point)
    _role("disaster_declarer", ("sites.access", "ra.access", "sites.disaster.declare"))
    sign_in(ra, RINA, roles=("disaster_declarer",))

    assert ra.post(CRISES, json={"hazard_code": "H01", **point}).status_code == 201
    refused = ra.post(CRISES, json={"hazard_code": "H14", **point})
    assert refused.status_code == 403
    assert refused.json["message"] == "You don't have permission to declare incidents."
    assert ra.get("/api/ra/map").json["declare_types"] == ["disaster"]
    monitoring = "/api/ra/crises/monitoring"
    assert ra.get(f"{monitoring}?type=disaster").json["can_declare"] is True
    assert ra.get(f"{monitoring}?type=incident").json["can_declare"] is False
    # Declaring only: the disaster can't be updated, closed or reopened.
    assert ra.get(f"{CRISES}/{disaster['id']}").json["can_manage"] is False
    note = {"note": "Water is going down."}
    assert ra.post(f"{CRISES}/{disaster['id']}/close", json=note).status_code == 403
    assert ra.put(f"{CRISES}/{disaster['id']}", json=note).status_code == 403

    _role("disaster_updater", ("sites.access", "ra.access", "sites.disaster.update"))
    sign_in(ra, RINA, roles=("disaster_updater",))
    assert ra.get("/api/ra/map").json["can_declare"] is False
    assert ra.post(CRISES, json={"hazard_code": "H01", **point}).status_code == 403
    assert ra.get(f"{CRISES}/{disaster['id']}").json["can_manage"] is True
    assert ra.get(f"{CRISES}/{incident['id']}").json["can_manage"] is False
    assert ra.post(f"{CRISES}/{disaster['id']}/close", json=note).status_code == 200
    assert ra.post(f"{CRISES}/{disaster['id']}/reopen", json=note).status_code == 200
    closing = ra.post(f"{CRISES}/{incident['id']}/close", json=note)
    assert closing.status_code == 403
    assert closing.json["message"] == (
        "You don't have permission to update, close or reopen incidents."
    )
    assert ra.put(f"{CRISES}/{incident['id']}", json=note).status_code == 403
