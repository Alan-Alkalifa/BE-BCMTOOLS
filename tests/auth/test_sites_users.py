"""The users SPAPM's Sites app pulls from BCM Tools: the key, the HR fields only (never roles,
passwords or sign-in data), what changed since `updated_since`, deactivated users sent as
inactive, and the pages."""

from datetime import datetime, timedelta

from app.extensions import db
from app.services.auth import sites_users
from tests.conftest import ALAN, PASSWORD, RINA, make_user

URL = "/api/integrations/sites/users"
KEY = "s3cret-sites-sync-key-0123456789"
HEADERS = {"X-Sites-Sync-Key": KEY}
FIELDS = {
    "id",
    "email",
    "name",
    "nip",
    "phone",
    "directorate",
    "sub_directorate",
    "org_group",
    "division",
    "department",
    "job_name",
    "org_level",
    "city",
    "province",
    "supervisor_email",
    "is_active",
    "updated_at",
}


def keyed(app, monkeypatch):
    monkeypatch.setitem(app.config, "SITES_SYNC_KEY", KEY)
    return app.test_client()  # no session: the key is the only way in


def test_only_the_sites_key_opens_the_users(app, monkeypatch):
    client = app.test_client()
    assert client.get(URL).status_code == 404  # no key set: the endpoint doesn't exist
    monkeypatch.setitem(app.config, "SITES_SYNC_KEY", KEY)
    assert client.get(URL).status_code == 401
    assert client.get(URL, headers={"X-Sites-Sync-Key": "wrong"}).status_code == 401
    answer = client.get(URL, headers=HEADERS)
    assert answer.status_code == 200 and answer.headers["Cache-Control"] == "no-store"
    assert (
        client.get(URL, headers=HEADERS, query_string={"updated_since": "soon"}).status_code == 422
    )


def test_each_user_carries_the_hr_fields_and_nothing_about_sign_in(app, monkeypatch):
    rina = make_user(
        RINA,
        roles=("bcm_admin",),
        password=PASSWORD,
        employee_id="R-100",
        mobile_phone="0812-0000-0000",
        job_title="BCM Officer",
        division="Business Continuity",
        supervisor_email="boss@example.co.id",
    )
    db.session.commit()
    data = keyed(app, monkeypatch).get(URL, headers=HEADERS).json
    assert data["format"] == 1 and data["generated_at"].endswith("Z")
    row = next(item for item in data["users"] if item["id"] == rina.id)
    assert set(row) == FIELDS
    assert (row["email"], row["name"], row["nip"], row["phone"], row["job_name"]) == (
        RINA["email"],
        RINA["name"],
        "R-100",
        "0812-0000-0000",
        "BCM Officer",
    )
    assert (row["division"], row["supervisor_email"], row["is_active"]) == (
        "Business Continuity",
        "boss@example.co.id",
        True,
    )
    # No secret or sign-in field anywhere in the answer.
    text = str(data).lower()
    for secret in ("password", "role", "permission", "auth_provider", "token", "locked", "login"):
        assert secret not in text
    assert rina.password_hash not in str(data)


def test_only_users_changed_since_are_sent_and_a_deactivated_one_is_inactive(app, monkeypatch):
    alan, rina = make_user(ALAN), make_user(RINA)
    alan.updated_at = rina.updated_at = datetime(2026, 12, 1, 3, 0)
    db.session.commit()
    client = keyed(app, monkeypatch)
    since = {"updated_since": "2026-12-10T00:00:00Z"}
    assert client.get(URL, headers=HEADERS, query_string=since).json["users"] == []

    rina.is_active = False  # deactivated in Administration > Users
    rina.updated_at = datetime(2026, 12, 12, 3, 0)
    db.session.commit()
    changed = client.get(URL, headers=HEADERS, query_string=since).json["users"]
    assert [(row["id"], row["is_active"]) for row in changed] == [(rina.id, False)]
    # Without updated_since: everyone.
    everyone = {row["id"] for row in client.get(URL, headers=HEADERS).json["users"]}
    assert {alan.id, rina.id} <= everyone


def test_many_users_come_a_page_at_a_time(app, monkeypatch):
    for number in range(5):
        make_user({"email": f"user{number}@example.co.id", "name": f"User {number}"})
    db.session.commit()
    client = keyed(app, monkeypatch)
    seen, cursor, pages = [], 0, 0
    while True:
        page = client.get(
            URL, headers=HEADERS, query_string={"page_size": 2, "cursor": cursor}
        ).json
        seen += [row["id"] for row in page["users"]]
        pages += 1
        if page["next_cursor"] is None:
            break
        cursor = page["next_cursor"]
    assert len(seen) == len(set(seen)) >= 5 and seen == sorted(seen) and pages >= 3


def test_the_export_reads_its_clock_for_generated_at(app, monkeypatch):
    at = datetime(2026, 12, 14, 3, 0) + timedelta(seconds=1)
    monkeypatch.setattr(sites_users, "now", lambda: at)
    assert sites_users.export()["generated_at"] == "2026-12-14T03:00:01Z"
