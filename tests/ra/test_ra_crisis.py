"""The location map, crisis events and the crisis playbook."""

import pytest

from app.extensions import db
from app.models.ra import RaCrisisEvent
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
    assert crisis["ref_no"].startswith("CR-") and crisis["ref_no"].endswith("-0001")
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

    sign_in(ra, RINA, roles=("bcm_user",))
    assert ra.get(url).json["can_manage"] is False
    assert ra.get("/api/ra/map").json["can_declare"] is False
    assert ra.post(CRISES, json={"hazard_code": "H01"}).status_code == 403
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
    row = db.session.scalars(db.select(RaCrisisEvent)).one()
    assert row.deleted_at is not None and row.deleted_by.email == RINA["email"]
    assert ra.get(CRISES).json["items"] == []
    assert ra.get("/api/ra/map").json["crises"] == []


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
