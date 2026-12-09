"""Alternate BCM Coordinators (MoM 26 Nov): optional, as many as the Group names; the workbook's
one set of cells holds them comma-separated."""

import io

import openpyxl

from app.extensions import db
from app.models import BiancaAssessment
from app.services.bianca import completeness
from app.services.bianca import demo_manage as demo
from app.services.bianca import layout as L
from tests.bianca.periods import made_last_year
from tests.bianca.test_demo import GROUP, masters
from tests.conftest import ALAN, make_user, sign_in

ANA = {"email": "ana@example.co.id", "name": "Ana Alternate"}
BUDI = {"email": "budi@example.co.id", "name": "Budi Backup"}
MIME = "multipart/form-data"


def _people():
    ana = make_user(ANA, **GROUP)
    ana.employee_id, ana.mobile_phone = "NIK-ANA", "0811-1"
    budi = make_user(BUDI, **GROUP)
    budi.employee_id, budi.mobile_phone = "NIK-BUDI", "0811-2"
    db.session.commit()
    return ana, budi


def test_alternates_are_optional_and_several(client):
    masters()
    owner = sign_in(client, ALAN)
    owner.directorate, owner.sub_directorate, owner.org_group = GROUP.values()
    ana, budi = _people()
    seeded = demo.seed(owner, 10)
    bia = next(b for b in seeded if completeness.problems(b) == [])
    db.session.commit()
    url = f"/api/bianca/assessments/{bia.id}"

    # None: nothing missing.
    response = client.put(url, json={"bcm_alternates": []})
    assert response.status_code == 200, response.json
    assert response.json["bcm_alternates"] == []
    assert not [p for p in response.json["problems"] if "Alternate" in p]

    # Two, picked from the directory: their details come from it.
    response = client.put(
        url,
        json={"bcm_alternates": [{"user_id": ana.id}, {"user_id": budi.id, "phone_2": "021-9"}]},
    )
    assert response.status_code == 200, response.json
    rows = response.json["bcm_alternates"]
    assert [row["name"] for row in rows] == ["Ana Alternate", "Budi Backup"]
    assert rows[1]["phone_2"] == "021-9" and rows[0]["user"]["id"] == ana.id
    saved = db.session.get(BiancaAssessment, bia.id)
    assert saved.bcm_alternate_id == ana.id
    assert saved.bcm_alternate == "Ana Alternate, Budi Backup"
    assert saved.bcm_alternate_nik == "NIK-ANA, NIK-BUDI"

    # One added but not picked: required.
    response = client.put(url, json={"bcm_alternates": [{"user_id": None}]})
    assert (
        "Sign Off Page > Alternate BCM Coordinator 1: pick the person." in response.json["problems"]
    )

    # The coordinator, or the same person twice, is refused.
    response = client.put(url, json={"bcm_alternates": [{"user_id": ana.id}, {"user_id": ana.id}]})
    assert response.status_code == 422
    assert "bcm_alternates.1.user_id" in response.json["details"]


def test_the_workbook_holds_them_comma_separated(client):
    masters()
    owner = sign_in(client, ALAN)
    owner.directorate, owner.sub_directorate, owner.org_group = GROUP.values()
    ana, budi = _people()
    seeded = demo.seed(owner, 10)
    bia = next(b for b in seeded if completeness.problems(b) == [])
    db.session.commit()
    client.put(
        f"/api/bianca/assessments/{bia.id}",
        json={"bcm_alternates": [{"user_id": ana.id}, {"user_id": budi.id}]},
    )
    exported = client.get(f"/api/bianca/assessments/{bia.id}/export")
    assert exported.status_code == 200
    book = openpyxl.load_workbook(io.BytesIO(exported.data))
    sign = book[L.SIGN]
    assert sign[L.SIGN_CELLS["bcm_alternate"][0]].value == "Ana Alternate, Budi Backup"
    assert sign[L.SIGN_CELLS["bcm_alternate_email"][0]].value == (
        "ana@example.co.id, budi@example.co.id"
    )

    # Uploaded again (next period: one BIA a Group a period): two Alternates, linked.
    made_last_year(*(b.id for b in seeded))
    imported = client.post(
        "/api/bianca/imports",
        data={"file": (io.BytesIO(exported.data), "bia.xlsx")},
        content_type=MIME,
    )
    assert imported.status_code in (200, 201), imported.json
    rows = imported.json["bcm_alternates"]
    assert [row["user_id"] for row in rows] == [ana.id, budi.id]
