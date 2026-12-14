"""One BIA a Group a period (MoM 8 Dec, app/services/bianca/period.py): another BIA of the
Group this year is refused on the web, on Upload Excel, when a draft moves to the Group, on
Submit and on renewal; last year's BIA doesn't count."""

from datetime import date, datetime

from app.extensions import db
from app.models import BiancaAssessment
from app.models.bianca import constants as c
from tests.bianca import test_approval as flow
from tests.bianca import test_import as workbook
from tests.bianca.periods import made_last_year
from tests.bianca.test_manage import MATE, _final
from tests.conftest import ALAN, RINA, make_user, sign_in

client_a = workbook.client_a
GROUP_B = {"directorate": "Dir B", "sub_directorate": "Sub B", "org_group": "Group B"}
YEAR = date.today().year


def _taken(ref_no: str, words: str = "a draft", group: str = "Group A") -> str:
    advice = (
        "Continue that draft, or delete it to start a new one."
        if words == "a draft"
        else f"The next one can be made from {YEAR + 1}."
    )
    return f"{group} already has a BIA for {YEAR}: {ref_no} ({words}). {advice}"


def test_upload_excel_is_refused_when_the_group_has_a_bia(client_a):
    first = client_a.post("/api/bianca/assessments", json={}).json
    response = workbook.upload(client_a, workbook.fill(workbook.template(client_a)))
    assert response.status_code == 422
    messages = [p["message"] for p in response.json["problems"]]
    assert f"org_group: {_taken(first['ref_no'])}" in messages
    assert db.session.scalar(db.select(db.func.count()).select_from(BiancaAssessment)) == 1

    made_last_year(first["id"])  # last year's BIA doesn't count
    assert workbook.upload(client_a, workbook.fill(workbook.template(client_a))).status_code == 201


def test_a_draft_cant_move_to_a_group_that_has_a_bia(client_a):
    make_user(RINA, **GROUP_B)
    sign_in(client_a, ALAN, roles=("bcm_admin",))  # a BCM Admin picks any Group
    of_b = client_a.post("/api/bianca/assessments", json=GROUP_B).json
    of_a = client_a.post("/api/bianca/assessments", json={}).json
    moved = client_a.put(f"/api/bianca/assessments/{of_a['id']}", json=GROUP_B)
    assert moved.status_code == 422
    assert moved.json["details"]["org_group"] == _taken(of_b["ref_no"], group="Group B")
    assert client_a.get(f"/api/bianca/assessments/{of_a['id']}").json["org_group"] == "Group A"
    # Saving without moving is fine.
    same = client_a.put(f"/api/bianca/assessments/{of_a['id']}", json={"group_description": "x"})
    assert same.status_code == 200


def test_submit_is_refused_when_the_group_has_another_bia(client_a):
    """Two BIAs of one Group this year (from before the rule): the second can't be submitted."""
    older = client_a.post("/api/bianca/assessments", json={}).json
    made_last_year(older["id"])
    bia = workbook.upload(client_a, workbook.fill(workbook.template(client_a))).json
    workbook.attach_org_structure(client_a, bia["id"])
    row = db.session.get(BiancaAssessment, older["id"])
    row.created_at = datetime.now()  # back in this year, as data from before the rule
    db.session.commit()
    signers = dict(zip(c.APPROVER_ROLES, (flow.GH, flow.HO, flow.BH), strict=True))
    ids = {role: make_user(person, **workbook.GROUP).id for role, person in signers.items()}
    client_a.put(f"/api/bianca/assessments/{bia['id']}", json={"signoff_users": ids})
    response = client_a.post(f"/api/bianca/assessments/{bia['id']}/submit")
    assert response.status_code == 422
    assert response.json["details"]["org_group"] == _taken(older["ref_no"])


def test_a_final_bia_of_this_year_isnt_renewed_until_next_year(client_a):
    final = _final(client_a)
    response = client_a.post(f"/api/bianca/assessments/{final['id']}/renew")
    assert response.status_code == 422
    assert response.json["details"]["renewal"] == _taken(final["ref_no"], "final")


def test_the_form_asks_before_anything_is_typed(client_a):
    url = "/api/bianca/org-period?directorate=Dir A&sub_directorate=Sub A&org_group=Group A"
    assert client_a.get(url).json == {
        "period": str(YEAR),
        "period_detail": {
            "key": f"year:{YEAR}",
            "label": str(YEAR),
            "starts_on": f"{YEAR}-01-01",
            "ends_on": f"{YEAR}-12-31",
            "window": None,
        },
        "taken": None,
        "message": None,
    }
    first = client_a.post("/api/bianca/assessments", json={}).json
    body = client_a.get(url).json
    assert body["taken"] == {
        "id": first["id"],
        "ref_no": first["ref_no"],
        "status": "draft",
        "created_by": ALAN["name"],
        "can_delete": True,  # their own draft: New BIA offers Delete (MoM 14 Dec)
    }
    assert body["message"] == _taken(first["ref_no"])
    # The BIA itself doesn't count against itself.
    assert client_a.get(f"{url}&assessment_id={first['id']}").json["taken"] is None

    # Someone else of the Group can't delete it: New BIA says whom to ask.
    make_user(MATE, **workbook.GROUP)
    sign_in(client_a, MATE)
    theirs = client_a.get(url).json["taken"]
    assert (theirs["can_delete"], theirs["created_by"]) == (False, ALAN["name"])

    # Once the owner deletes it, the Group is free again.
    sign_in(client_a, ALAN)
    assert client_a.delete(f"/api/bianca/assessments/{first['id']}").status_code == 204
    assert client_a.get(url).json["taken"] is None
