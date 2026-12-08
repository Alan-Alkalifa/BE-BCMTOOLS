"""BIA configuration, persistence compatibility, publication and workbook consumers."""

import io
import json
from copy import deepcopy
from pathlib import Path

import openpyxl
import pytest

from app.extensions import db
from app.models import BiancaConfigVersion, Permission, Role
from app.services.bianca import config, imports, template, template_compact
from app.services.bianca import layout as workbook_layout
from app.services.bianca import layout_compact as layout
from app.services.bianca.defaults import default_payload
from app.services.bianca.reference import item_identity
from app.services.reports.xlsx_editor import XlsxPackage
from tests.bianca.periods import made_last_year
from tests.conftest import ALAN, RINA, make_user, sign_in

BASE = "/api/admin/bianca-config/versions"
GROUP = {"directorate": "Dir", "sub_directorate": "Sub", "org_group": "Group"}


@pytest.fixture
def admin(client):
    config.seed()
    db.session.commit()
    sign_in(client, ALAN, roles=("administrator",))
    user = make_user(ALAN, roles=("administrator",), **GROUP)
    return client, user


def draft(client):
    response = client.post(BASE)
    assert response.status_code == 201, response.json
    return response.json


def save(client, version, payload=None):
    return client.put(
        f"{BASE}/{version['id']}",
        json={
            "revision": version["revision"],
            "name": version["name"],
            "notes": None,
            "payload": payload or version["payload"],
        },
    )


def publish(client, version):
    url = f"{BASE}/{version['id']}"
    response = client.post(url + "/request-publish", json={"revision": version["revision"]})
    assert response.status_code == 200, response.json
    requested = response.json
    assert (
        client.post(url + "/publish", json={"revision": requested["revision"]}).status_code == 403
    )
    sign_in(client, RINA, roles=("administrator",))
    result = client.post(url + "/publish", json={"revision": requested["revision"]})
    assert result.status_code == 200, result.json
    return result.json


def set_loss_alert(payload, value):
    """The alert is the Very High band's minimum; the lower bands give up their bounds."""
    payload["loss_alert_idr"] = value
    for band in payload["financial_bands"]:
        band.pop("max_idr", None)
        band["min_idr"] = value if band["code"] == "very_high" else None


def extra_grade(payload):
    payload["staff_grades"].append(
        {
            "code": "specialists",
            "label": "Specialists",
            "min_level": 12,
            "max_level": 13,
            "active": True,
            "requires_note": False,
        }
    )
    return payload


MTD_MASTER = "/api/masterdata/mtd"


def suggested_master(client, values):
    items = [{"value": value, "label": value} for value in values]
    response = client.put(MTD_MASTER + "/suggested", json={"items": items})
    assert response.status_code == 200, response.json
    return response.json


def test_expected_mtd_master_projects_contexts_and_keeps_existing_version(admin):
    client, _ = admin
    previous = client.post("/api/bianca/assessments", json=GROUP).json
    options = [
        {
            "code": "IT2",
            "label": "Two hours",
            "value": "2 hours",
            "category": "Business Critical",
            "use_non_it": False,
        },
        {"code": "NA", "label": "Not applicable", "value": "NA", "use_it": False},
        {
            "code": "SLA",
            "label": "According to SLA",
            "value": "SLA",
            "use_it": False,
            "active": False,
        },
    ]
    master = client.put(MTD_MASTER + "/options", json={"items": options})
    assert master.status_code == 200, master.json
    version = draft(client)
    saved = save(client, version, deepcopy(version["payload"]))
    assert saved.status_code == 200, saved.json
    publish(client, saved.json)
    active = client.get("/api/bianca/lookups").json
    assert active["expected_mtd"] == [{"value": "2 hours", "category": "Business Critical"}]
    assert active["dependency_mtd"] == ["NA"]
    assert active["list_items"]["dependency_mtd"][0]["label"] == "Not applicable"
    old = client.get("/api/bianca/lookups", query_string={"assessment_id": previous["id"]}).json
    assert "SLA" in old["dependency_mtd"] and len(old["expected_mtd"]) > 1
    exported = client.get("/api/bianca/imports/template", query_string=GROUP)
    mtd = openpyxl.load_workbook(io.BytesIO(exported.data))["MST_MTD Time"]
    assert mtd["D4"].value == "2 hours" and mtd["D5"].value is None
    assert mtd["E4"].value == "NA" and mtd["E5"].value is None


def test_suggested_mtd_is_mapped_by_horizon_not_option_position(admin):
    client, _ = admin
    version = draft(client)
    suggested_master(client, list(reversed(version["payload"]["suggested_mtd"])))
    payload = deepcopy(version["payload"])
    payload["suggested_mtd_by_period"] = {"Day 2": "1 week"}
    saved = save(client, version, payload)
    assert saved.status_code == 200, saved.json
    publish(client, saved.json)
    for loss, expected in [
        ([0, 4_000_000_001], "1 day"),
        ([0, 0, 4_000_000_001], "1 week"),
        ([0, 4_000_000_000], "4 weeks"),
    ]:
        calculated = client.post(
            "/api/bianca/calculate",
            json={"functions": [{"name": "Payments", "loss": loss + [0] * (8 - len(loss))}]},
        )
        assert calculated.status_code == 200, calculated.json
        assert calculated.json["functions"][0]["recommended_suggested_mtd"] == expected


@pytest.mark.parametrize("compact", [False, True])
def test_download_uses_published_impact_and_recovery_parameters(admin, compact):
    client, _ = admin
    version = draft(client)
    suggested_master(client, [*version["payload"]["suggested_mtd"], "5 weeks"])
    payload = deepcopy(version["payload"])
    set_loss_alert(payload, 123_000_000)
    payload["score_alert"] = 2
    payload["percentages"].append("65%")
    payload["expected_support_capacity"] = ["65%"]
    payload["office_location_labels"]["work_from_home"] = "Remote work"
    if compact:
        payload["max_functions"] -= 1
    response = save(client, version, payload)
    assert response.status_code == 200, response.json
    published = publish(client, response.json)

    response = client.get("/api/bianca/imports/template", query_string=GROUP)
    assert response.status_code == 200, response.json
    workbook = openpyxl.load_workbook(io.BytesIO(response.data))
    if not compact:
        # The bank's workbook gets no sheet of its own: only the hidden BIANCA sheet, which
        # names the configuration the template was made with.
        assert "BIA Configuration" not in workbook.sheetnames
        meta = dict(workbook[workbook_layout.META].values)
        assert meta["config_version"] == published["code"]
        offices = [row[2] for row in workbook[workbook_layout.OFFICES].values]
        assert "Remote work" in offices
    else:
        guidance = dict(workbook["BIA Configuration"].values)
        assert guidance["BIA configuration"] == published["code"]
        assert float(guidance["Financial loss alert (IDR)"]) == 123_000_000
        assert int(guidance["Impact score alert"]) == 2
        assert "Remote work" in guidance["Office location types"]

    if compact:
        lists = workbook[layout.LISTS]
        assert [lists["E2"].value, lists["E3"].value] == ["Remote work", "Hyspace"]
        sign = workbook[layout.SIGN]
        sign.cell(layout.sign_row("main_location_id"), 4, "Remote work")
        sign.cell(layout.sign_row("alt_location_id"), 4, "Hyspace")
        buffer = io.BytesIO()
        workbook.save(buffer)
        read = imports.read_workbook(buffer.getvalue())
        assert not read.errors
        assert read.payload["main_location_mode"] == "work_from_home"
        assert read.payload["alt_location_mode"] == "hyspace"
        mtd_col = layout.LISTS_FIXED["suggested_mtd"]
        recovery_col = layout.LISTS_FIXED["expected_support_capacity"]
        impact = workbook[layout.P1]
        assert lists[f"{mtd_col}10"].value == "5 weeks"
        assert lists[f"{recovery_col}2"].value == "65%"
        assert any(
            rule.formula1 == f'INDIRECT("Lists!${mtd_col}$2:${mtd_col}$10")'
            for rule in impact.data_validations.dataValidation
        )
        assert any(
            rule.formula1 == f'INDIRECT("Lists!${recovery_col}$2:${recovery_col}$2")'
            for rule in workbook[layout.P3].data_validations.dataValidation
        )
    else:
        assert workbook[workbook_layout.OFFICES]["C4"].value == "Remote work"
        impact = workbook[workbook_layout.P1]
        assert workbook[workbook_layout.MTD_TIME]["C12"].value == "5 weeks"
        assert workbook["MST_Generic Value"]["H4"].value == "65%"
        assert workbook["MST_Generic Value"]["H5"].value is None
        assert any(
            rule.formula1 == "INDIRECT(\"'MST_MTD Time'!$C$4:$C$12\")"
            for rule in impact.data_validations.dataValidation
        )
        recovery = XlsxPackage(response.data).sheet(workbook_layout.P3).root
        assert any(
            element.text == "'MST_Generic Value'!$H$4:$H$4"
            for element in recovery.iter(f"{{{template.XM}}}f")
        )

    thresholds = {
        float(rule.formula[0])
        for block in impact.conditional_formatting
        for rule in impact.conditional_formatting[block]
        if rule.type == "cellIs"
    }
    assert {123_000_000, 2} <= thresholds


def test_seed_is_frozen_and_idempotent(admin):
    before = config.seed()
    assert config.seed().id == before.id
    frozen = json.loads(
        (Path(__file__).parents[2] / "migrations/data/bianca_config_v1.json").read_text(
            encoding="utf-8"
        )
    )
    assert before.payload == frozen == default_payload()


def test_requires_config_permissions_and_csrf(admin):
    client, _ = admin
    assert client.get(BASE).status_code == 200
    assert client.post(BASE, headers={"X-CSRF-Token": "bad"}).status_code == 403
    sign_in(client, RINA)
    assert client.get(BASE).status_code == 403
    assert client.post(BASE).status_code == 403


def test_published_configuration_is_immutable_and_single_draft(admin):
    client, _ = admin
    active = client.get(BASE).json["items"][0]
    assert save(client, active).status_code == 409
    version = draft(client)
    assert client.post(BASE).status_code == 409
    assert version["payload"] == active["payload"]


@pytest.mark.parametrize(
    ("active_code", "occupied_code", "expected_code"),
    [("V2", None, "V3"), ("V9", None, "V10"), ("V2", "V3", "V4")],
)
def test_draft_number_follows_version_code_instead_of_database_id(
    admin, active_code, occupied_code, expected_code
):
    client, actor = admin
    baseline = config.active_version()
    baseline.status, baseline.slot = "retired", None
    db.session.flush()
    active = BiancaConfigVersion(
        id=3,
        code=active_code,
        name=f"BIA configuration {active_code}",
        status="active",
        slot="active",
        payload=deepcopy(baseline.payload),
        based_on_id=baseline.id,
        created_by_id=actor.id,
    )
    db.session.add(active)
    if occupied_code:
        db.session.add(
            BiancaConfigVersion(
                id=20,
                code=occupied_code,
                name=f"BIA configuration {occupied_code}",
                status="retired",
                payload=deepcopy(baseline.payload),
            )
        )
    db.session.commit()

    version = draft(client)

    assert version["code"] == expected_code
    assert version["name"] == f"BIA configuration {expected_code}"
    assert version["previous_version"] == active_code
    assert version["payload"] == config.view(active)["payload"]

    response = client.delete(f"{BASE}/{version['id']}", json={"revision": version["revision"]})
    assert response.status_code == 204
    assert draft(client)["code"] == expected_code


@pytest.mark.parametrize(
    "kind", ["overlap", "reversed", "duplicate", "missing_bound", "bad_capacity", "bad_step"]
)
def test_invalid_parameter_relationships_are_rejected(admin, kind):
    client, _ = admin
    version = draft(client)
    payload = deepcopy(version["payload"])
    if kind == "overlap":
        payload["staff_grades"][1]["min_level"] = 3
    elif kind == "reversed":
        payload["staff_grades"][0]["min_level"] = 4
    elif kind == "duplicate":
        payload["staff_grades"][1]["code"] = "staff_senior"
    elif kind == "missing_bound":
        payload["staff_grades"][0]["max_level"] = None
    elif kind == "bad_capacity":
        payload["upstream_capacity"].append("123%")
    else:
        payload["signoff_steps"][0]["signer_mode"] = "chosen"
    assert save(client, version, payload).status_code == 422
    assert config.get(version["id"]).revision == 1


def test_financial_bands_have_ordered_bounds_and_follow_the_loss_alert(admin):
    client, _ = admin
    version = draft(client)
    payload = deepcopy(version["payload"])
    bands = {band["code"]: band for band in payload["financial_bands"]}
    assert bands["very_high"]["min_idr"] == payload["loss_alert_idr"]
    assert (bands["high"]["min_idr"], bands["high"]["max_idr"]) == (2e9, 4e9)
    # A band may leave its bounds empty; an empty bound isn't stored.
    del bands["medium"]["min_idr"]
    bands["medium"]["max_idr"] = None
    response = save(client, version, payload)
    assert response.status_code == 200, response.json
    saved = {band["code"]: band for band in config.get(version["id"]).payload["financial_bands"]}
    assert "min_idr" not in saved["medium"] and "max_idr" not in saved["medium"]
    assert saved["low"]["max_idr"] == 3e8


@pytest.mark.parametrize("issue", ["alert_differs", "very_high_max", "reversed", "overlap"])
def test_invalid_financial_bands_are_rejected(admin, issue):
    client, _ = admin
    version = draft(client)
    payload = deepcopy(version["payload"])
    bands = {band["code"]: band for band in payload["financial_bands"]}
    if issue == "alert_differs":
        payload["loss_alert_idr"] = 5e9
    elif issue == "very_high_max":
        bands["very_high"]["max_idr"] = 9e9
    elif issue == "reversed":
        bands["high"]["min_idr"] = 5e9
    else:
        bands["low"]["max_idr"] = 4e8
    assert save(client, version, payload).status_code == 422
    assert config.get(version["id"]).revision == 1


@pytest.mark.parametrize(
    "issue",
    [
        "too_few",
        "too_many",
        "duplicate",
        "bad_code",
        "long_code",
        "missing_coordinator",
        "coordinator_moved",
        "optional_coordinator",
        "extra_creator",
        "optional_final",
    ],
)
def test_invalid_dynamic_approval_steps_are_rejected(admin, issue):
    client, _ = admin
    version = draft(client)
    payload = deepcopy(version["payload"])
    steps = payload["signoff_steps"]
    if issue == "too_few":
        payload["signoff_steps"] = steps[:1]
    elif issue == "too_many":
        steps.extend({**steps[-1], "code": f"reviewer_{i}"} for i in range(17))
    elif issue == "duplicate":
        steps[1]["code"] = steps[-1]["code"]
    elif issue == "bad_code":
        steps[1]["code"] = "Bad-Code"
    elif issue == "long_code":
        steps[1]["code"] = "x" * 41
    elif issue == "missing_coordinator":
        steps[0]["code"] = "other_creator"
    elif issue == "coordinator_moved":
        steps[0], steps[1] = steps[1], steps[0]
    elif issue == "optional_coordinator":
        steps[0]["required"] = False
    elif issue == "extra_creator":
        steps[1]["signer_mode"] = "creator"
    else:
        steps[-1]["required"] = False
    assert save(client, version, payload).status_code == 422
    assert config.get(version["id"]).revision == 1


def test_removing_a_grade_from_a_draft_preserves_existing_bias(admin):
    client, _ = admin
    old = client.post("/api/bianca/assessments", json={"staff_senior": 2}).json
    baseline = deepcopy(config.active_version().payload)
    version = draft(client)
    payload = deepcopy(version["payload"])
    payload["staff_grades"] = [
        grade for grade in payload["staff_grades"] if grade["code"] != "staff_senior"
    ]
    response = save(client, version, payload)
    assert response.status_code == 200, response.json
    saved = response.json
    assert saved["payload"]["staff_grades"] == payload["staff_grades"]
    assert config.active_version().payload == baseline
    assert any(
        change["path"] == ["staff_grades", "staff_senior"] and change["change"] == "removed"
        for change in saved["changes"]
    )

    active = publish(client, saved)
    make_user(RINA, roles=("administrator",), **GROUP)
    made_last_year(old["id"])  # one BIA a Group a period
    new = client.post("/api/bianca/assessments", json={"staff_middle": 3}).json
    assert new["config_version_id"] == active["id"] and new["total_staff"] == 3
    made_last_year(new["id"])
    assert "staff_senior" not in client.get("/api/bianca/lookups").json["staff_grades"]
    rejected = client.post(
        "/api/bianca/assessments", json={"personnel_counts": {"staff_senior": 2}}
    )
    assert rejected.status_code == 422

    sign_in(client, ALAN, roles=("administrator",))
    old_lookups = client.get(f"/api/bianca/lookups?assessment_id={old['id']}").json
    assert "staff_senior" in old_lookups["staff_grades"]
    old_detail = client.get(f"/api/bianca/assessments/{old['id']}").json
    assert old_detail["total_staff"] == 2
    assert old_detail["config_version_id"] == old["config_version_id"]
    assert (
        client.put(
            f"/api/bianca/assessments/{old['id']}",
            json={"personnel_counts": {"staff_senior": 4}},
        ).json["total_staff"]
        == 4
    )


@pytest.mark.parametrize("keep_inactive", [False, True])
def test_cannot_remove_all_active_grades(admin, keep_inactive):
    client, _ = admin
    version = draft(client)
    payload = deepcopy(version["payload"])
    payload["staff_grades"] = (
        [{**payload["staff_grades"][0], "active": False}] if keep_inactive else []
    )
    assert save(client, version, payload).status_code == 422
    assert config.get(version["id"]).revision == 1


def test_revision_conflict_and_edit_withdraws_publication(admin):
    client, _ = admin
    version = draft(client)
    updated = save(client, version).json
    assert save(client, version).status_code == 409
    requested = client.post(
        f"{BASE}/{updated['id']}/request-publish", json={"revision": updated["revision"]}
    ).json
    edited = save(client, requested).json
    assert edited["requested_by_id"] is None
    assert (
        client.post(
            f"{BASE}/{edited['id']}/publish", json={"revision": edited["revision"]}
        ).status_code
        == 409
    )


def test_new_version_changes_new_bias_and_preserves_old_bias(admin):
    client, _ = admin
    old = client.post("/api/bianca/assessments", json={"staff_senior": 2}).json
    version = draft(client)
    payload = extra_grade(deepcopy(version["payload"]))
    set_loss_alert(payload, 100)
    payload["frequencies"] = ["Weekly"]
    updated = save(client, version, payload).json
    active = publish(client, updated)
    make_user(RINA, roles=("administrator",), **GROUP)
    made_last_year(old["id"])  # one BIA a Group a period
    new = client.post("/api/bianca/assessments", json={"personnel_counts": {"specialists": 7}}).json
    assert new["config_version_id"] == active["id"] and new["total_staff"] == 7
    made_last_year(new["id"])
    assert client.get(f"/api/bianca/assessments/{old['id']}").json["total_staff"] == 2
    assert (
        client.get(f"/api/bianca/lookups?assessment_id={old['id']}").json["loss_alert_idr"]
        == 4_000_000_000
    )
    assert client.get("/api/bianca/lookups").json["loss_alert_idr"] == 100
    assert (
        client.post(
            "/api/bianca/assessments", json={"functions": [{"name": "X", "frequency": "Daily"}]}
        ).status_code
        == 422
    )
    sign_in(client, ALAN, roles=("administrator",))
    assert (
        client.put(
            f"/api/bianca/assessments/{old['id']}",
            json={"functions": [{"name": "X", "frequency": "Daily"}]},
        ).status_code
        == 200
    )


def test_structured_lists_round_trip_and_project_active_choices(admin):
    client, _ = admin
    version = draft(client)
    items = version["list_items"]["frequencies"]
    daily = next(item for item in items if item["code"] == "Daily")
    assert daily == {
        "code": "Daily",
        "label": "Daily",
        "text": None,
        "active": True,
        **item_identity("frequencies", "Daily"),
    }

    items = [
        {"code": "Weekly", "label": "Every week", "text": "Once per week", "active": True},
        {**daily, "active": False},
        {"code": "Monthly", "label": "Monthly", "text": None, "active": True},
    ]
    items = [{**item, **item_identity("frequencies", item["code"])} for item in items]
    payload = {**version["payload"], "frequencies": ["Weekly", "Monthly"]}
    response = client.put(
        f"{BASE}/{version['id']}",
        json={
            "revision": version["revision"],
            "name": version["name"],
            "payload": payload,
            "list_items": {"frequencies": items},
        },
    )
    assert response.status_code == 200, response.json
    saved = client.get(f"{BASE}/{version['id']}").json
    assert saved["list_items"]["frequencies"] == items
    assert saved["payload"]["frequencies"] == ["Weekly", "Monthly"]
    changes = [item for item in saved["changes"] if item["part"] == "frequencies"]
    weekly = [item for item in changes if item["path"][:2] == ["frequencies", "Weekly"]]
    assert {item["path"][-1] for item in weekly} == {"label", "text", "@order"}
    assert all(len(item["path"]) >= 2 for item in changes)
    assert (
        next(item for item in changes if item["path"] == ["frequencies", "Daily", "active"])[
            "current_value"
        ]
        is False
    )
    assert (
        client.get("/api/bianca/lookups").json["list_items"]["frequencies"]
        == version["list_items"]["frequencies"]
    )

    # A client that only sends the old payload can still save without losing metadata.
    saved = save(client, saved).json
    assert saved["list_items"]["frequencies"] == items
    publish(client, saved)
    lookups = client.get("/api/bianca/lookups").json
    assert lookups["frequencies"] == ["Weekly", "Monthly"]
    assert lookups["list_items"]["frequencies"] == [items[0], items[2]]


@pytest.mark.parametrize("issue", ["duplicates", "different_codes", "inactive_fixed_code"])
def test_structured_lists_reject_invalid_changes(admin, issue):
    client, _ = admin
    version = draft(client)
    key = "yes_no" if issue == "inactive_fixed_code" else "frequencies"
    items = deepcopy(version["list_items"][key])
    if issue == "duplicates":
        items.append(dict(items[0]))
    elif issue == "different_codes":
        items.reverse()
    else:
        items.append({"code": "Maybe", "label": "Maybe", "text": None, "active": False})
    response = client.put(
        f"{BASE}/{version['id']}",
        json={
            "revision": version["revision"],
            "name": version["name"],
            "payload": version["payload"],
            "list_items": {key: items},
        },
    )
    assert response.status_code == 422, response.json
    assert config.get(version["id"]).revision == version["revision"]


def test_completed_workbook_references_and_stable_typed_ids(admin):
    client, _ = admin
    active = config.active_version()
    original = deepcopy(active.payload)
    version = client.get(f"{BASE}/{active.id}").json
    for key in ("generic_values", "downstream_capacity", "expected_support_capacity"):
        assert {"NA", "SLA"} <= set(version["payload"][key])
    assert len(version["payload"]["financial_bands"]) == 5
    assert {x["score"] for x in version["payload"]["impact_matrix"]} == {1, 2, 3}
    assert version["list_items"]["yes_no"][0]["id"] == "1"
    assert version["list_items"]["yes_no"][1]["id"] == "0"
    assert version["list_items"]["yes_no"][0]["value"] == "Yes"
    assert version["list_items"]["yes_no"][0]["data_type"] == "string"
    assert active.payload == original
    new = draft(client)
    assert new["payload"]["guides"]["attestation"] == original["guides"]["attestation"]
    assert new["changes"] == []
    assert "it_dependency" in new["payload"]["guides"]


def test_editing_recovery_does_not_change_other_guides_or_attestation(admin):
    client, _ = admin
    version = draft(client)
    payload = deepcopy(version["payload"])
    original = payload["guides"]["recovery"]
    payload["guides"]["recovery"] += " tes tes"
    response = save(client, version, payload)
    assert response.status_code == 200, response.json
    changes = response.json["changes"]
    assert len(changes) == 1
    assert changes[0]["path"] == ["guides", "recovery"]
    assert changes[0]["previous_value"] == original
    assert changes[0]["current_value"] == original + " tes tes"
    assert (
        response.json["payload"]["guides"]["attestation"]
        == version["payload"]["guides"]["attestation"]
    )


def test_personnel_export_is_styled_versioned_and_permission_checked(admin):
    client, _ = admin
    version = draft(client)
    payload = deepcopy(version["payload"])
    payload["staff_grades"][0]["label"] = "=1+1"
    payload["staff_grades"][1]["active"] = False
    saved = save(client, version, payload).json
    url = f"{BASE}/{saved['id']}/personnel.xlsx"
    response = client.get(url)
    assert response.status_code == 200
    assert saved["code"] in response.headers["Content-Disposition"]
    wb = openpyxl.load_workbook(io.BytesIO(response.data))
    ws = wb["Personnel levels"]
    assert ws["C6"].value == "=1+1" and ws["C6"].data_type == "s"
    assert ws["D6"].value == 1 and ws["E6"].value == 3
    assert ws["G7"].value == "Inactive"
    assert ws.freeze_panes == "D6" and ws.auto_filter.ref == "A5:H10"
    assert ws.page_setup.orientation == "landscape"
    assert ws["A5"].font.bold and ws["A5"].fill.fgColor.rgb.endswith("B0170F")
    assert config.get(saved["id"]).revision == saved["revision"]
    assert client.get(f"{BASE}/99999/personnel.xlsx").status_code == 404
    sign_in(client, RINA)
    assert client.get(url).status_code == 403


@pytest.mark.parametrize("issue", ["wrong_id", "wrong_value", "missing_score"])
def test_reference_metadata_cannot_change_choice_meaning(admin, issue):
    client, _ = admin
    version = draft(client)
    body = {
        "name": version["name"],
        "revision": version["revision"],
        "payload": deepcopy(version["payload"]),
        "list_items": deepcopy(version["list_items"]),
    }
    if issue == "missing_score":
        body["payload"]["impact_matrix"][0]["score"] = 1
    else:
        body["list_items"]["yes_no"][0]["id" if issue == "wrong_id" else "value"] = "wrong"
    response = client.put(f"{BASE}/{version['id']}", json=body)
    assert response.status_code == 422, response.json
    assert config.get(version["id"]).revision == version["revision"]


def test_unknown_grade_and_fixed_signer_checks(admin):
    client, _ = admin
    assert (
        client.post(
            "/api/bianca/assessments", json={"personnel_counts": {"unknown": 3}}
        ).status_code
        == 422
    )
    version = draft(client)
    payload = deepcopy(version["payload"])
    payload["signoff_steps"][1].update(signer_mode="fixed", user_id=99999)
    assert save(client, version, payload).status_code == 422


def test_dynamic_personnel_and_periods_round_trip_in_excel(admin):
    client, user = admin
    old_bytes = template.build_template(user)
    version = draft(client)
    payload = extra_grade(deepcopy(version["payload"]))
    payload["periods"] = ["Day 1", "Day 2", "Day 3"]
    payload["it_slots"], payload["dependency_slots"] = 2, 3
    updated = save(client, version, payload).json
    publish(client, updated)
    cfg = config.load()
    book = openpyxl.load_workbook(io.BytesIO(template.build_template(user)))
    dynamic = layout.for_config(cfg)
    for i, row in enumerate(dynamic.RA_GRADE_ROWS.values()):
        book[layout.RA].cell(row, 4, i)
    book[layout.P1].cell(dynamic.P1_FIRST_ROW, dynamic.P1_NAME_COL, "Payments")
    for offset in range(3):
        book[layout.P1].cell(dynamic.P1_FIRST_ROW, dynamic.P1_LOSS_COL + offset, offset)
        book[layout.P1].cell(dynamic.P1_FIRST_ROW, dynamic.P1_REG_COL + offset, 1)
        book[layout.P1].cell(dynamic.P1_FIRST_ROW, dynamic.P1_CUST_COL + offset, 2)
    out = io.BytesIO()
    book.save(out)
    reading = imports.read_workbook(out.getvalue(), None, user)
    assert not reading.errors
    assert reading.payload["personnel_counts"]["specialists"] == 5
    assert reading.payload["functions"][0]["loss"] == [0, 1, 2]
    assert reading.payload["config_version_id"] == cfg.version_id
    legacy = imports.read_workbook(old_bytes, None, user)
    assert legacy.payload["config_version_id"] != cfg.version_id
    assert len(legacy.cfg.PERIODS) == 8


def test_bia_only_users_can_search_signers(admin):
    client, _ = admin
    role = Role(code="bia_only", name="BIA only")
    role.permissions = [
        db.session.scalar(db.select(Permission).where(Permission.code == "bianca.access"))
    ]
    db.session.add(role)
    db.session.commit()
    sign_in(client, RINA, roles=("bia_only",))
    assert client.get("/api/users?permission=bianca.access").status_code == 200


def test_seed_command_preserves_existing_payload(admin, app):
    row = config.seed()
    row.payload = {**row.payload, "loss_alert_idr": 123}
    db.session.commit()
    result = app.test_cli_runner().invoke(args=["bianca", "seed-config"])
    assert result.exit_code == 0
    assert config.load().LOSS_ALERT_IDR == 123


@pytest.mark.parametrize("shape", ["reordered", "added", "removed", "replaced_final", "optional"])
def test_configured_signers_and_order_are_snapshotted_at_submit(admin, shape):
    from tests.bianca.test_import import attach_org_structure, fill, upload

    client, _ = admin
    old = client.post("/api/bianca/assessments", json={"staff_senior": 2}).json
    original_steps = client.get(f"/api/bianca/lookups?assessment_id={old['id']}").json[
        "signoff_steps"
    ]
    signer = make_user(RINA, directorate="Other", sub_directorate="Other", org_group="Other")
    version = draft(client)
    payload = deepcopy(version["payload"])
    if shape in {"added", "replaced_final", "optional"}:
        payload["signoff_steps"].insert(
            1,
            {
                "code": "business_reviewer",
                "title": "Business reviewer",
                "required": shape != "optional",
                "signer_mode": "chosen",
                "user_id": None,
            },
        )
    if shape == "removed":
        payload["signoff_steps"] = [payload["signoff_steps"][0], payload["signoff_steps"][-1]]
    elif shape == "replaced_final":
        payload["signoff_steps"].pop()
    for step in payload["signoff_steps"][1:]:
        if step["required"]:
            step.update(signer_mode="fixed", user_id=signer.id)
    if shape == "reordered":
        payload["signoff_steps"][1], payload["signoff_steps"][2] = (
            payload["signoff_steps"][2],
            payload["signoff_steps"][1],
        )
    published = publish(client, save(client, version, payload).json)
    sign_in(client, ALAN, roles=("administrator",))
    assert (
        client.get(f"/api/bianca/lookups?assessment_id={old['id']}").json["signoff_steps"]
        == original_steps
    )
    # Use the same complete content fixture, with the masters it references.
    from app.models import Application, RaLocation

    db.session.add_all(
        [
            Application(application_code="OMNI", application_name="Omni", rto_hours="6", rpo="LDB"),
            RaLocation(name="Graha CIMB", code="HO-0001", kind="head_office"),
            RaLocation(name="Menara", code="HO-0002", kind="head_office"),
        ]
    )
    db.session.commit()
    wb = openpyxl.load_workbook(io.BytesIO(client.get("/api/bianca/imports/template").data))
    sign_row = next(
        row[0].row
        for row in wb[layout.SIGN].iter_rows(min_col=2, max_col=2)
        if row[0].value == "Approval template"
    )
    for index, step in enumerate(payload["signoff_steps"], start=1):
        assert wb[layout.SIGN].cell(sign_row + index, 2).value == f"{index}. {step['title']}"
        assert wb[layout.SIGN].cell(sign_row + index, 4).value.startswith(step["code"] + " — ")
    made_last_year(old["id"])  # one BIA a Group a period
    bia = upload(client, fill(wb)).json
    assert bia["config_version_id"] == published["id"]
    assert bia["approval_problems"] == []
    attach_org_structure(client, bia["id"])
    submitted = client.post(f"/api/bianca/assessments/{bia['id']}/submit").json
    expected_roles = [step["code"] for step in payload["signoff_steps"]]
    assert [s["role"] for s in submitted["signoffs"]] == expected_roles
    expected_pending = next(
        step["code"] for step in payload["signoff_steps"][1:] if step["required"]
    )
    assert submitted["pending_role"] == expected_pending
    for step, signoff in zip(payload["signoff_steps"][1:], submitted["signoffs"][1:], strict=True):
        assert signoff["user_id"] == (signer.id if step["required"] else None)
        assert signoff["status"] == ("pending" if step["required"] else None)
    sign_in(client, RINA)
    assert client.get(f"/api/bianca/assessments/{bia['id']}").status_code == 200
    assert client.put(f"/api/bianca/assessments/{bia['id']}", json={}).status_code == 403


def test_legacy_template_10_uses_baseline_not_active_version(admin):
    client, user = admin
    wb = openpyxl.load_workbook(io.BytesIO(template_compact.build_template(user)))
    wb[layout.META].cell(2, 2, "1.0")
    for row in (7, 8):
        wb[layout.META].cell(row, 1).value = None
        wb[layout.META].cell(row, 2).value = None
    version = draft(client)
    payload = extra_grade(deepcopy(version["payload"]))
    publish(client, save(client, version, payload).json)
    out = io.BytesIO()
    wb.save(out)
    reading = imports.read_workbook(out.getvalue(), None, user)
    assert not reading.errors
    assert reading.cfg.code == "V1" and len(reading.cfg.GRADES) == 5


def test_bia_config_openapi_references_resolve(app):
    import yaml

    from app.docs import SPEC_PATH

    spec = yaml.safe_load(SPEC_PATH.read_text())

    def visit(value):
        if isinstance(value, dict):
            for key, item in value.items():
                if key == "$ref" and item.startswith("#/"):
                    target = spec
                    for part in item[2:].split("/"):
                        target = target[part]
                else:
                    visit(item)
        elif isinstance(value, list):
            for item in value:
                visit(item)

    visit({k: v for k, v in spec["paths"].items() if "bianca-config" in k})
    visit(spec["components"]["schemas"]["BiancaConfigPayload"])


def test_mismatched_workbook_configuration_headers_are_refused(admin):
    client, user = admin
    wb = openpyxl.load_workbook(io.BytesIO(template_compact.build_template(user)))
    version = draft(client)
    payload = deepcopy(version["payload"])
    payload["periods"] = ["Day 1", "Day 2", "Day 3"]
    active = publish(client, save(client, version, payload).json)
    wb[layout.META].cell(7, 2, active["id"])
    wb[layout.META].cell(8, 2, active["code"])
    out = io.BytesIO()
    wb.save(out)
    reading = imports.read_workbook(out.getvalue(), None, user)
    assert any("headers" in error.message for error in reading.errors)


def test_a_configuration_the_workbook_cant_hold_gets_the_compact_template(admin):
    client, user = admin
    assert template.fits_workbook(config.load())
    v24 = openpyxl.load_workbook(io.BytesIO(template.build_template(user)))
    assert "Part 1 Impact Assessment" in v24.sheetnames
    assert v24["BIANCA"].cell(7, 1).value == "config_version_id"
    version = draft(client)
    payload = deepcopy(version["payload"])
    payload["periods"] = ["Day 1", "Day 2", "Day 3"]
    publish(client, save(client, version, payload).json)
    assert not template.fits_workbook(config.load())
    compact = openpyxl.load_workbook(io.BytesIO(template.build_template(user)))
    assert layout.P1 in compact.sheetnames
    sign_row = layout.SIGN_FIRST_ROW + len(layout.SIGN_FIELDS) + 2
    for index, step in enumerate(config.load().SIGNOFF_STEPS, start=1):
        assert compact[layout.SIGN].cell(sign_row + index, 2).value == f"{index}. {step['title']}"
        assert compact[layout.SIGN].cell(sign_row + index, 4).value.startswith(step["code"] + " — ")
