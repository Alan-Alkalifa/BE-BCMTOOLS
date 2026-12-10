"""Master business function (MoM 10 Dec): what the Groups put in their BIAs is recorded, one
version per BIA, for another Group to look up (the content copied, the name locked); Upload
Excel names the functions already in it; Master data renames a row, takes it off the lookup and
shows what changed from one version to the next."""

import io
import json

from app.extensions import db
from app.models import (
    AuditEvent,
    BiancaFunction,
    BiancaFunctionMaster,
    BiancaFunctionVersion,
)
from app.services.bianca import function_master
from tests.bianca import test_import as workbook
from tests.bianca.periods import made_last_year
from tests.conftest import ALAN, RINA, make_user, sign_in

GROUP_A = {"directorate": "Dir A", "sub_directorate": "Sub A", "org_group": "Group A"}
GROUP_B = {"directorate": "Dir B", "sub_directorate": "Sub B", "org_group": "Group B"}
BASE = "/api/bianca/assessments"
ADMIN = "/api/masterdata/business-functions"


def fn(name="Payments", **over):
    return {
        "name": name,
        "loss": [1, 2, 3, 4, 5, 6, 7, 8],
        "regulatory_scores": [1] * 8,
        "customer_scores": [2] * 8,
        "suggested_mtd": "1 day",
        "expected_mtd": "1 day",
        "description": "Pays the bills",
        **over,
    }


client_a = workbook.client_a  # the masters, and Alan of Group A signed in


def _bia(client, functions):
    response = client.post(BASE, json={"functions": functions})
    assert response.status_code == 201, [p["message"] for p in response.json["problems"]]
    return response.json


def _as(client, person, roles=("bcm_user",), **group):
    make_user(person, roles=roles, **group)
    sign_in(client, person, roles=roles)


def _masters():
    return db.session.scalars(
        db.select(BiancaFunctionMaster).order_by(BiancaFunctionMaster.id)
    ).all()


def test_a_saved_draft_records_its_functions_one_version_each(client_a):
    assert function_master.name_key("  PAYments \t and  Co ") == "payments and co"
    bia = _bia(client_a, [fn(), fn("Clearing")])
    (pay, clearing) = _masters()
    assert (pay.org_group, pay.name, pay.directorate) == ("Group A", "Payments", "Dir A")
    assert [v.assessment_id for v in pay.versions] == [bia["id"]]
    assert pay.versions[0].content["description"] == "Pays the bills"
    assert "category" not in pay.versions[0].content  # what the app works out isn't kept
    assert clearing.name == "Clearing"

    # Saved again: the same version, brought up to date; a function taken out leaves the master.
    client_a.put(f"{BASE}/{bia['id']}", json={"functions": [fn(description="Pays every bill")]})
    db.session.expire_all()
    (pay,) = _masters()
    assert len(pay.versions) == 1 and pay.versions[0].content["description"] == "Pays every bill"

    # Deleted: nothing of it is left.
    assert client_a.delete(f"{BASE}/{bia['id']}").status_code == 204
    db.session.expire_all()
    assert _masters() == []


def test_another_group_looks_it_up_copies_it_and_cannot_retype_the_name(client_a):
    own = _bia(client_a, [fn()])
    # Its own BIA's functions are no lookup for it.
    found = client_a.get(f"/api/bianca/function-masters?assessment_id={own['id']}").json
    assert found["items"] == []

    _as(client_a, RINA, **GROUP_B)
    found = client_a.get("/api/bianca/function-masters?q=pay").json["items"]
    assert [(row["name"], row["org_group"]) for row in found] == [("Payments", "Group A")]
    assert found[0]["latest"]["ref_no"] == own["ref_no"]
    master_id = found[0]["id"]
    copied = client_a.get(f"/api/bianca/function-masters/{master_id}/content").json["function"]
    assert copied["description"] == "Pays the bills" and copied["lookup_master_id"] == master_id

    # Saved with a name of its own: the master's name stays; the rest is the Group's to change.
    copied.update(name="Something else", description="Our way of paying")
    bia = _bia(client_a, [copied])
    saved = bia["functions"][0]
    assert saved["name"] == "Payments" and saved["description"] == "Our way of paying"
    assert saved["lookup_master_id"] == master_id
    assert saved["lookup"]["org_group"] == "Group A"
    # Group B has a row of its own now.
    assert [(m.org_group, m.name) for m in _masters()] == [
        ("Group A", "Payments"),
        ("Group B", "Payments"),
    ]
    # An unknown row is refused, naming the function's field.
    response = client_a.put(
        f"{BASE}/{bia['id']}", json={"functions": [fn(lookup_master_id=999999)]}
    )
    assert response.status_code == 422
    assert "functions.1.name" in response.json["details"]


def test_a_later_bia_adds_a_version_and_the_report_says_what_changed(client_a):
    first = _bia(client_a, [fn()])
    made_last_year(first["id"])
    _bia(client_a, [fn(loss=[1, 2, 3, 4, 5, 6, 7, 9], expected_mtd="4 hours")])
    (master,) = _masters()
    assert len(master.versions) == 2

    _as(client_a, RINA, roles=("bcm_admin",), **GROUP_A)
    detail = client_a.get(f"{ADMIN}/{master.id}").json
    old, new = detail["report"]
    assert old["first"] and old["changes"] == []
    changed = {(c["part"], c["field"]): (c["before"], c["after"]) for c in new["changes"]}
    assert changed[("Part 1", "Cumulative financial loss (IDR) · Week 4")] == ("8", "9")
    assert changed[("Part 2a", "Expected MTD")] == ("1 day", "4 hours")
    assert len(changed) == 2


def test_master_data_renames_and_takes_a_row_off_the_lookup(client_a):
    _bia(client_a, [fn(), fn("Clearing")])
    pay, clearing = _masters()

    # A BCM user can't open Master data.
    assert client_a.get(ADMIN).status_code == 403
    _as(client_a, RINA, roles=("bcm_admin",), **GROUP_B)
    page = client_a.get(f"{ADMIN}?q=pay").json
    assert [row["name"] for row in page["items"]] == ["Payments"]
    assert page["items"][0]["versions"] == 1 and page["directorates"] == ["Dir A"]

    clash = client_a.patch(f"{ADMIN}/{pay.id}", json={"name": " clearing "})
    assert clash.status_code == 422
    assert clash.json["details"]["name"] == (
        "Group A has a business function named Clearing already."
    )
    renamed = client_a.patch(f"{ADMIN}/{pay.id}", json={"name": "Payments and transfers"}).json
    assert renamed["name"] == "Payments and transfers"
    off = client_a.patch(f"{ADMIN}/{pay.id}", json={"is_active": False}).json
    assert off["is_active"] is False
    assert [(e["kind"], e["old_value"], e["new_value"]) for e in off["events"]] == [
        ("renamed", "Payments", "Payments and transfers"),
        ("deactivated", None, None),
    ]
    assert (
        db.session.scalar(
            db.select(db.func.count(AuditEvent.id)).where(
                AuditEvent.event.like("masterdata.business_function.%")
            )
        )
        == 2
    )
    # Off the lookup.
    assert [row["name"] for row in client_a.get("/api/bianca/function-masters").json["items"]] == [
        "Clearing"
    ]
    assert client_a.get(f"/api/bianca/function-masters/{pay.id}/content").status_code == 404


def test_a_renamed_row_keeps_its_versions_when_its_bia_is_saved_again(client_a):
    bia = _bia(client_a, [fn()])
    (pay,) = _masters()
    pay.name, pay.name_key = "Payments and transfers", "payments and transfers"
    db.session.commit()
    client_a.put(f"{BASE}/{bia['id']}", json={"functions": [fn(description="again")]})
    db.session.expire_all()
    (pay,) = _masters()  # found by the name its version has
    assert (
        pay.name == "Payments and transfers" and pay.versions[0].content["description"] == "again"
    )


def test_upload_excel_names_the_functions_in_the_master_and_can_take_them(client_a):
    filled = workbook.fill(workbook.template(client_a))
    buffer = io.BytesIO()
    filled.save(buffer)  # once: saving closes the template's pictures
    data = buffer.getvalue()
    # Group B has "Payments" (the workbook's function, complete) in the master.
    first = client_a.post(
        "/api/bianca/imports",
        data={"file": (io.BytesIO(data), "a.xlsx")},
        content_type=workbook.MIME,
    ).json
    complete = {
        key: value
        for key, value in first["functions"][0].items()
        if key not in function_master.COMPUTED
    }
    complete["it_dependencies"] = [
        {k: v for k, v in row.items() if k not in function_master.COMPUTED_IT}
        for row in complete["it_dependencies"]
    ]
    assert client_a.delete(f"{BASE}/{first['id']}").status_code == 204
    _as(client_a, RINA, **GROUP_B)
    _bia(client_a, [{**complete, "description": "Group B's way"}])
    (master,) = _masters()
    master_id = master.id

    sign_in(client_a, ALAN)
    preview = client_a.post(
        "/api/bianca/imports/preview",
        data={"file": (io.BytesIO(data), "bia.xlsx")},
        content_type=workbook.MIME,
    ).json
    (match,) = preview["master_matches"]
    assert (match["seq"], match["name"]) == (1, "Payments")
    assert [row["org_group"] for row in match["matches"]] == ["Group B"]

    # Kept as the file has it by default; `use_master` takes the master's content.
    response = client_a.post(
        "/api/bianca/imports",
        data={"file": (io.BytesIO(data), "bia.xlsx"), "use_master": json.dumps({"1": master_id})},
        content_type=workbook.MIME,
    )
    assert response.status_code == 201, [p["message"] for p in response.json["problems"]]
    (saved,) = response.json["functions"]
    assert saved["description"] == "Group B's way" and saved["lookup_master_id"] == master_id

    # A row that isn't there is refused.
    made_last_year(response.json["id"])
    refused = client_a.post(
        "/api/bianca/imports",
        data={"file": (io.BytesIO(data), "bia.xlsx"), "use_master": json.dumps({"1": 999999})},
        content_type=workbook.MIME,
    )
    assert refused.status_code == 422
    assert any("functions.1.lookup_master_id" in p["message"] for p in refused.json["problems"])


def test_the_master_fills_itself_from_the_bias_made_before_it(client_a):
    _bia(client_a, [fn()])
    db.session.execute(db.delete(BiancaFunctionVersion))
    db.session.execute(db.delete(BiancaFunctionMaster))
    db.session.commit()
    _as(client_a, RINA, **GROUP_B)
    found = client_a.get("/api/bianca/function-masters").json["items"]
    assert [row["name"] for row in found] == ["Payments"]
    # Run again: nothing more.
    assert function_master.sync_all()["masters"] == 1
    assert db.session.scalar(db.select(db.func.count(BiancaFunction.id))) == 1
