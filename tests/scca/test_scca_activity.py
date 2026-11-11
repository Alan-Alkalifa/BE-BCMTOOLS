"""SCCA activity is written to the audit log and shown to administrators."""

import pytest

from app.extensions import db
from app.models import AuditEvent
from app.models.scca import SIGNOFF_ROLES
from tests.conftest import ALAN, RINA, sign_in
from tests.scca.scca_seed import finalise_linked, interdependency
from tests.scca.test_scca_approval import (  # noqa: F401
    ANSWERS,
    as_signer,
    create,
    mails,
    ready,
    url,
)

SCCA = "/api/admin/audit/events?kind=scca"


def events(assessment_id: int | None = None) -> list[AuditEvent]:
    query = db.select(AuditEvent).where(AuditEvent.event.like("scca.%")).order_by(AuditEvent.id)
    if assessment_id is not None:
        query = query.where(AuditEvent.target_id == assessment_id)
    return list(db.session.scalars(query))


def names(rows) -> list[str]:
    return [row.event for row in rows]


@pytest.fixture
def admin_view(client):
    """Sign in as an administrator and read the SCCA activity."""

    def read(query: str = ""):
        sign_in(client, RINA, roles=["administrator"])
        response = client.get(SCCA + query)
        assert response.status_code == 200, response.json
        return response.json["items"]

    return read


def test_every_write_is_logged_with_what_changed(signed_in):
    draft = create(signed_in)
    created = events(draft["id"])[-1]
    assert created.event == "scca.created"
    assert created.username == ALAN["email"].lower()
    assert created.target_type == "scca_assessments"
    assert created.detail["ref_no"] == draft["ref_no"]
    assert created.detail["application"] == draft["application_name"]
    assert created.detail["category_to"] == draft["result"]["final_category"]

    signed_in.put(url(draft), json={"country": "Singapore", "justification": "Workaround"})
    updated = events(draft["id"])[-1]
    assert updated.event == "scca.updated"
    assert updated.detail["sections"] == ["details", "result"]
    assert updated.detail["fields"] == ["country", "justification"]

    # Saving without a change writes nothing.
    count = len(events())
    signed_in.put(url(draft), json={"country": "Singapore"})
    signed_in.put(url(draft, "answers"), json={"answers": ANSWERS})
    assert len(events()) == count

    lower = [{**row, "rating": 1} for row in ANSWERS]
    signed_in.put(url(draft, "answers"), json={"answers": lower})
    ratings = events(draft["id"])[-1]
    assert ratings.event == "scca.ratings_saved"
    # The new category's standard replaces the CIMBN recovery block.
    assert ratings.detail["sections"] == ["rating", "recovery"]
    assert ratings.detail["category_from"] == draft["result"]["final_category"]
    assert ratings.detail["category_to"] != ratings.detail["category_from"]

    link = interdependency("upstream", "Payment Gateway")
    finalise_linked(link)
    signed_in.put(url(draft, "interdependencies"), json={"interdependencies": [link]})
    assert events(draft["id"])[-1].event == "scca.interdependencies_saved"


def test_the_approval_flow_comments_and_downloads_are_logged(signed_in, mails):  # noqa: F811
    draft = ready(signed_in)
    signed_in.post(url(draft, "submit"))
    as_signer(signed_in, SIGNOFF_ROLES[0])
    signed_in.post(url(draft, "comments"), json={"tab": "result", "body": "Check the RTO"})
    signed_in.post(url(draft, "approve"), json={"note": "Fine"})
    as_signer(signed_in, SIGNOFF_ROLES[1])
    signed_in.post(url(draft, "reject"), json={"note": "RTO is wrong"})
    sign_in(signed_in, ALAN)
    signed_in.post(url(draft, "submit"))
    for role in SIGNOFF_ROLES:
        as_signer(signed_in, role)
        signed_in.post(url(draft, "approve"))
    sign_in(signed_in, ALAN)
    assert signed_in.get(url(draft, "report.pdf")).status_code == 200

    rows = events(draft["id"])
    flow = [name for name in names(rows) if name not in {"scca.created", "scca.updated"}]
    assert flow == [
        "scca.submitted",
        "scca.comment_added",
        "scca.approved",
        "scca.rejected",
        "scca.submitted",
        *["scca.approved"] * len(SIGNOFF_ROLES),
        "scca.finalised",
        "scca.report_downloaded",
    ]
    by_name = {row.event: row for row in rows}
    assert by_name["scca.comment_added"].detail["tab"] == "result"
    assert by_name["scca.comment_added"].detail["note"] == "Check the RTO"
    assert by_name["scca.rejected"].detail["role"] == SIGNOFF_ROLES[1]
    assert by_name["scca.rejected"].detail["note"] == "RTO is wrong"
    assert by_name["scca.finalised"].actor_id is None
    assert by_name["scca.report_downloaded"].detail["format"] == "pdf"


def test_admins_read_and_search_scca_activity(signed_in, admin_view):
    first = create(signed_in, application_name="Core Banking")
    create(signed_in, application_code="HRP", application_name="HR Portal")
    signed_in.post("/api/auth/logout", headers={"X-CSRF-Token": "csrf-test"})

    everything = admin_view()
    assert {row["detail"]["application"] for row in everything} == {"Core Banking", "HR Portal"}
    assert all(row["event"].startswith("scca.") for row in everything)
    assert everything[0]["actor"] == "Alan Alkalifa"

    assert [row["detail"]["application"] for row in admin_view("&q=core")] == ["Core Banking"]
    assert [row["detail"]["ref_no"] for row in admin_view(f"&q={first['ref_no']}")] == [
        first["ref_no"]
    ]
    assert len(admin_view("&q=alan")) == 2
    assert [row["target_id"] for row in admin_view(f"&assessment_id={first['id']}")] == [
        first["id"]
    ]
    assert admin_view("&event=approved") == []

    # The sign-in and admin view leaves SCCA activity out.
    general = signed_in.get("/api/admin/audit/events").json["items"]
    assert not any(row["event"].startswith("scca.") for row in general)


def test_scca_activity_needs_the_audit_permission(signed_in):
    sign_in(signed_in, RINA, roles=["bcm_admin"])
    assert signed_in.get(SCCA).status_code == 403
