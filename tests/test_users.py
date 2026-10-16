import httpx
import respx

from app.extensions import db
from app.graph import GRAPH_BASE_URL, GraphClient
from app.models import User
from app.services import users

JPEG = b"\xff\xd8\xff\xe0fake-jpeg"

CLAIMS = {
    "oid": "oid-1",
    "tid": "tenant-1",
    "name": "Alan Alkalifa",
    "preferred_username": "alan@example.co.id",
    "roles": ["BCM.Admin"],
}

PROFILE = {
    "@odata.context": "https://graph.microsoft.com/v1.0/$metadata#users/$entity",
    "id": "oid-1",
    "displayName": "Alan Alkalifa",
    "givenName": "Alan",
    "surname": "Alkalifa",
    "mail": "alan.alkalifa@example.co.id",
    "userPrincipalName": "alan@example.co.id",
    "jobTitle": "Engineer",
    "department": "IT",
    "businessPhones": ["+62 21 000"],
    "city": "Jakarta",
}


def test_upsert_creates_then_updates_one_row(app):
    users.upsert_from_sign_in(CLAIMS, PROFILE)
    users.upsert_from_sign_in({**CLAIMS, "roles": []}, {**PROFILE, "jobTitle": "Lead"})

    rows = db.session.execute(db.select(User)).scalars().all()
    assert len(rows) == 1
    user = rows[0]
    assert user.entra_oid == "oid-1"
    assert user.tenant_id == "tenant-1"
    assert user.email == "alan.alkalifa@example.co.id"
    assert user.job_title == "Lead"
    assert user.business_phones == ["+62 21 000"]
    assert user.roles == []
    assert user.graph_profile["city"] == "Jakarta"
    assert "@odata.context" not in user.graph_profile
    assert user.last_login_at is not None


def test_upsert_falls_back_to_claims_without_profile(app):
    user = users.upsert_from_sign_in(CLAIMS, {})
    assert user.display_name == "Alan Alkalifa"
    assert user.email == "alan@example.co.id"
    assert user.graph_profile is None


@respx.mock
def test_fetch_profile_returns_empty_on_graph_error():
    respx.get(f"{GRAPH_BASE_URL}/me").mock(return_value=httpx.Response(403))
    assert users.fetch_profile("token") == {}


class FakeMsal:
    def acquire_token_by_auth_code_flow(self, flow, args):
        return {"access_token": "token", "id_token_claims": CLAIMS}


@respx.mock
def test_callback_saves_user(app, client, monkeypatch):
    monkeypatch.setattr("app.auth._msal_app", lambda cache=None: FakeMsal())
    respx.get(f"{GRAPH_BASE_URL}/me").mock(return_value=httpx.Response(200, json=PROFILE))
    respx.get(f"{GRAPH_BASE_URL}/me/photos/240x240/$value").mock(
        return_value=httpx.Response(200, content=JPEG, headers={"Content-Type": "image/jpeg"})
    )
    with client.session_transaction() as session:
        session["auth_flow"] = {"state": "s"}
        session["auth_next"] = "/plans"

    response = client.get("/auth/callback?code=c&state=s")

    assert response.headers["Location"] == "/plans"
    user = db.session.execute(db.select(User).filter_by(entra_oid="oid-1")).scalar_one()
    assert user.department == "IT"
    assert user.photo == JPEG


@respx.mock
def test_get_my_photo_falls_back_to_default_size():
    respx.get(f"{GRAPH_BASE_URL}/me/photos/240x240/$value").mock(return_value=httpx.Response(404))
    respx.get(f"{GRAPH_BASE_URL}/me/photo/$value").mock(
        return_value=httpx.Response(200, content=JPEG, headers={"Content-Type": "image/png"})
    )
    with GraphClient("token") as graph:
        assert graph.get_my_photo() == (JPEG, "image/png")


@respx.mock
def test_fetch_photo_without_photo_and_on_error():
    route = respx.get(url__regex=rf"{GRAPH_BASE_URL}/me/photos?/.*").mock(
        return_value=httpx.Response(404)
    )
    assert users.fetch_photo("token") is None
    route.mock(return_value=httpx.Response(500))
    assert users.fetch_photo("token") is users.KEEP_PHOTO


def test_photo_is_kept_when_graph_fails_and_cleared_when_removed(app):
    users.upsert_from_sign_in(CLAIMS, PROFILE, (JPEG, "image/jpeg"))
    user = users.upsert_from_sign_in(CLAIMS, PROFILE, users.KEEP_PHOTO)
    assert user.photo == JPEG
    user = users.upsert_from_sign_in(CLAIMS, PROFILE, None)
    assert user.photo is None
    assert user.photo_content_type is None


def test_my_photo(app, client):
    with client.session_transaction() as session:
        session["user"] = {"id": "oid-1", "name": "Alan Alkalifa", "email": None, "roles": []}
    users.upsert_from_sign_in(CLAIMS, PROFILE, None)
    assert client.get("/api/me/photo").status_code == 404
    assert client.get("/api/me/profile").json["has_photo"] is False

    users.upsert_from_sign_in(CLAIMS, PROFILE, (JPEG, "image/jpeg"))
    response = client.get("/api/me/photo")
    assert response.status_code == 200
    assert response.data == JPEG
    assert response.content_type == "image/jpeg"
    assert "no-cache" in response.headers["Cache-Control"]
    assert client.get("/api/me/profile").json["has_photo"] is True

    cached = client.get("/api/me/photo", headers={"If-None-Match": response.headers["ETag"]})
    assert cached.status_code == 304


def test_my_profile(app, client):
    with client.session_transaction() as session:
        session["user"] = {"id": "oid-1", "name": "Alan Alkalifa", "email": None, "roles": []}
    assert client.get("/api/me/profile").status_code == 404

    users.upsert_from_sign_in(CLAIMS, PROFILE)
    response = client.get("/api/me/profile")

    assert response.status_code == 200
    assert response.json["job_title"] == "Engineer"
    assert response.json["business_phones"] == ["+62 21 000"]
    assert response.json["graph_profile"]["city"] == "Jakarta"
    assert response.json["last_login_at"].endswith("Z")


def test_my_profile_requires_login(client):
    assert client.get("/api/me/profile").status_code == 401
