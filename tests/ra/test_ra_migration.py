"""Administration > RA migration: signed RA workbooks brought in a run, as SCCA migration. The
Griya CIMB Niaga 2 workbook (all 33 hazards rated, four names in its sign-off boxes, no dates)
is the signed case; a branch workbook exported by BCM Tools with one hazard rated is a draft."""

import io
import json
from pathlib import Path

import openpyxl
import pytest

from app.extensions import db
from app.models import AuditEvent, RaAssessment, RaAttachment, RaLocation
from app.services.ra import migration, reports, texts
from tests.conftest import ALAN, RINA, make_user, sign_in
from tests.ra.ra_seed import seed_ra_formula
from tests.ra.test_ra_api import ASSESSMENTS, create, create_location
from tests.ra.test_ra_branch import branch_inputs, create_branch

DATA = Path(__file__).parent.parent / "data"
GRIYA = (DATA / "ra_ho_griya_niaga_2.xlsx").read_bytes()
ADMIN = "/api/admin/ra-migration"
NEW = {"province": "Banten", "city": "Tangerang Selatan", "district": "Pondok Aren"}
SIGNED = {"assessment_date": "10-Mar-2025", "approved_on": "20-Mar-2025"}
BERNARD = {"email": "bernard@example.co.id", "name": "Bernard Budidharma"}


@pytest.fixture
def admin(signed_in):
    seed_ra_formula()
    seed_ra_formula("branch")
    sign_in(signed_in, ALAN, roles=("administrator",))
    return signed_in


def manifest(rows: list[dict]) -> bytes:
    book = openpyxl.load_workbook(io.BytesIO(migration.manifest_template()))
    sheet = book["Manifest"]
    titles = {cell.value: cell.column for cell in sheet[1]}
    keys = {key: title for key, title, _hint in migration.MANIFEST_COLUMNS}
    for offset, row in enumerate(rows):
        for key, value in row.items():
            sheet.cell(row=3 + offset, column=titles[keys[key]], value=value)
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


def upload(client, path: str, files: dict[str, bytes], rows: list[dict] | None, **options):
    data = {
        "files": [(io.BytesIO(content), name) for name, content in files.items()],
        "options": json.dumps(options),
    }
    if rows is not None:
        data["manifest"] = (io.BytesIO(manifest(rows)), "manifest.xlsx")
    return client.post(path, data=data, content_type="multipart/form-data")


def test_the_preview_says_what_each_workbook_becomes_and_saves_nothing(admin):
    rows = [
        {"file": "griya-2025.xlsx", **NEW, **SIGNED},
        {"file": "griya-2026.xlsx", **NEW, "assessment_date": "02-Feb-2026"},
    ]
    files = {
        "griya-2025.xlsx": GRIYA,
        "griya-2026.xlsx": GRIYA,
        "no-address.xlsx": GRIYA,
        "notes.xlsx": b"not a workbook",
    }
    plan = upload(admin, f"{ADMIN}/preview", files, rows).json
    items = {item["file"]: item for item in plan["items"]}
    first = items["griya-2025.xlsx"]
    assert (first["state"], first["outcome"], first["kind"]) == ("ready", "final", "head_office")
    assert first["building"] == {**NEW, "name": "Griya CIMB Niaga 2", "new": True, "id": None,
        "code": None, "kind": "head_office",
        "address": "Jl. Wahid Hasyim Blok B4 No.3 Bintaro Jaya Sektor 7 Tangerang 15224",
        "zip_code": "15224"}  # fmt: skip
    assert (first["reason"], first["period_year"], first["due_date"]) == (
        "new_building", 2025, "2026-03-10",
    )  # fmt: skip
    assert first["ratings"]["rated"] == first["ratings"]["total"] == 33
    assert [person["name"] for person in first["people"]][::3] == ["Legiran", "Bernard Budidharma"]
    # The later workbook of the same new building renews it; without an approved-on day it is a
    # draft.
    second = items["griya-2026.xlsx"]
    assert (second["outcome"], second["reason"]) == ("draft", "annual_review")
    assert second["reasons"] == ["No approved-on day in the manifest or the sign-off boxes."]
    # Not listed in the manifest: the new building lacks its address parts. Its name is the
    # same as the others, but without a date it is blocked first.
    blocked = items["no-address.xlsx"]
    assert blocked["state"] == "blocked"
    assert "No date in the sign-off boxes" in blocked["message"]
    assert "needs its province, city, district in the manifest" in blocked["message"]
    assert items["notes.xlsx"]["state"] == "unreadable"
    assert (plan["counts"]["final"], plan["counts"]["draft"], plan["counts"]["new_buildings"]) == (
        1, 1, 1,
    )  # fmt: skip
    assert db.session.scalar(db.select(db.func.count(RaAssessment.id))) == 0
    assert db.session.scalar(db.select(db.func.count(RaLocation.id))) == 0


def test_a_signed_workbook_becomes_an_approved_ra_marked_migrated(admin, outbox):
    make_user(BERNARD, roles=("bcm_admin",))
    rows = [
        {"file": "griya-2025.xlsx", **NEW, **SIGNED},
        {"file": "griya-2026.xlsx", **NEW, "assessment_date": "02-Feb-2026"},
    ]
    files = {"griya-2025.xlsx": GRIYA, "griya-2026.xlsx": GRIYA}
    response = upload(admin, f"{ADMIN}/runs", files, rows)
    assert response.status_code == 201, response.json
    run = response.json
    assert (run["imported"], run["failed"], run["finished"], run["can_undo"]) == (2, 0, True, True)
    final_row, draft_row = run["items"]
    assert final_row["location_created"] is True and draft_row["location_created"] is False

    final = db.session.get(RaAssessment, final_row["id"])
    assert (final.status, final.ref_no, final.reason) == (
        "approved",
        "RA-2025-0001",
        "new_building",
    )
    assert final.approved_outside_on.isoformat() == "2025-03-20"
    assert final.migration_run_id == run["id"] and final.migrated_at is not None
    assert final.rated_count == 33 and final.highest_residual_level == "Medium"
    # The workbook's names on its steps, approved outside BCM Tools; a user when the name is one.
    signed = {row.role: row for row in final.signoffs if row.approved_at}
    steps = {step.code: step for step in texts.steps(final.formula_version)}
    names = {steps[role].report_box: row.name for role, row in signed.items()}
    assert names == {1: "Legiran", 2: "Unit Critical Business Function", 3: "Crispina Arumardi",
                     4: "Bernard Budidharma"}  # fmt: skip
    assert {row.comment for row in signed.values()} == {migration.OUTSIDE}
    bcm_head = next(row for role, row in signed.items() if steps[role].report_box == 4)
    assert (
        bcm_head.signer.email == BERNARD["email"] and bcm_head.signed_on.isoformat() == "2025-03-20"
    )
    assert final.lic_name == "Legiran" and final.lic_user is None
    assert len(final.profile_snapshot["call_tree"]) == 39
    # The new building is approved at once, with the workbook's profile.
    building = final.location
    assert (building.code, building.approval_status, building.is_active) == (
        "HO-0001",
        "approved",
        True,
    )
    assert (len(building.contacts), len(building.occupants), len(building.call_tree)) == (8, 39, 39)

    draft = db.session.get(RaAssessment, draft_row["id"])
    assert (draft.status, draft.reason, draft.renewal_of_id) == ("draft", "annual_review", final.id)
    assert draft.created_by.email == ALAN["email"] and draft.lic_user.email == ALAN["email"]
    assert draft.licom_name == "Crispina Arumardi"

    detail = admin.get(f"{ASSESSMENTS}/{final.id}").json
    assert detail["migrated"]["approved_outside_on"] == "2025-03-20"
    workbook = admin.get(detail["migrated"]["workbook"]["url"])
    assert workbook.status_code == 200 and workbook.data == GRIYA
    events = {e.event for e in db.session.scalars(db.select(AuditEvent))}
    assert {"ra.migrated", "ra.migration_run"} <= events
    assert not outbox  # no emails

    # The same workbooks again: already in BCM Tools.
    again = upload(admin, f"{ADMIN}/preview", files, rows).json
    assert [item["state"] for item in again["items"]] == ["skipped", "blocked"]
    assert (
        again["items"][0]["message"]
        == "Already in BCM Tools as RA-2025-0001, same building and year."
    )
    assert "already has an RA in progress (RA-2026-0001)" in again["items"][1]["message"]


def test_an_existing_building_is_found_by_its_id_and_keeps_its_profile(admin):
    building = create_location(admin, name="Menara Uji")
    rows = [{"file": "a.xlsx", "building_code": building["code"].lower(), **SIGNED}]
    run = upload(admin, f"{ADMIN}/runs", {"a.xlsx": GRIYA}, rows).json
    assessment = db.session.get(RaAssessment, run["items"][0]["id"])
    assert assessment.location_id == building["id"] and assessment.status == "approved"
    assert assessment.location.contacts == []  # its profile stays as it was
    assert len(assessment.profile_snapshot["contacts"]) == 8  # the RA keeps the workbook's
    wrong = upload(admin, f"{ADMIN}/preview", {"b.xlsx": GRIYA}, [
        {"file": "b.xlsx", "building_code": "BR-0001", **SIGNED},
    ]).json  # fmt: skip
    assert wrong["items"][0]["message"] == "No building has the ID BR-0001."


def test_a_branch_workbook_with_hazards_left_comes_in_as_a_draft(admin):
    branch = create_branch(admin)
    assessment = create(admin, location_id=branch["id"])
    ratings = [{"code": "H01", **branch_inputs(3, 2, 2, 3, 1, 2), "mitigation": "Pompa air."}]
    admin.put(f"{ASSESSMENTS}/{assessment['id']}/ratings", json={"ratings": ratings})
    data = reports.build_excel(db.session.get(RaAssessment, assessment["id"]))
    db.session.delete(db.session.get(RaAssessment, assessment["id"]))
    db.session.commit()
    rows = [{"file": "kcp.xlsx", "approved_on": "20-Mar-2025", "assessment_date": "10-Mar-2025"}]
    plan = upload(admin, f"{ADMIN}/preview", {"kcp.xlsx": data}, rows).json["items"][0]
    assert (plan["state"], plan["kind"], plan["outcome"]) == ("ready", "branch", "draft")
    assert plan["building"]["id"] == branch["id"]
    assert plan["reasons"][0].endswith("hazards not rated.")
    left_out = upload(admin, f"{ADMIN}/preview", {"kcp.xlsx": data}, rows, skip=["kcp.xlsx"]).json
    assert left_out["items"][0]["message"] == "Left out of this run."


def test_a_run_goes_in_parts_and_can_be_undone(admin):
    rows = [{"file": "a.xlsx", **NEW, **SIGNED}]
    run = admin.post(f"{ADMIN}/runs/start").json
    assert run["finished"] is False
    added = upload(admin, f"{ADMIN}/runs/{run['id']}/files", {"a.xlsx": GRIYA}, rows).json
    assert added["items"][0]["state"] == "imported"
    done = admin.post(f"{ADMIN}/runs/{run['id']}/finish").json
    assert done["finished"] is True and done["imported"] == 1 and done["can_undo"] is True
    assert admin.post(f"{ADMIN}/runs/{run['id']}/finish").status_code == 422
    assert admin.get(f"{ADMIN}/runs").json["items"][0]["id"] == run["id"]

    undone = admin.post(f"{ADMIN}/runs/{run['id']}/undo")
    assert undone.status_code == 200, undone.json
    assert undone.json["undone_at"] and undone.json["can_undo"] is False
    assert db.session.scalar(db.select(db.func.count(RaAssessment.id))) == 0
    assert db.session.scalar(db.select(db.func.count(RaAttachment.id))) == 0
    assert db.session.scalar(db.select(db.func.count(RaLocation.id))) == 0  # its new building
    assert admin.post(f"{ADMIN}/runs/{run['id']}/undo").status_code == 422


def test_a_run_that_was_built_on_cant_be_undone(admin):
    rows = [{"file": "a.xlsx", **NEW, **SIGNED}]
    run = upload(admin, f"{ADMIN}/runs", {"a.xlsx": GRIYA}, rows).json
    final = db.session.get(RaAssessment, run["items"][0]["id"])
    renewal = create(admin, location_id=final.location_id, period_year=2026,
                     assessment_date="2026-03-01")  # fmt: skip
    assert db.session.get(RaAssessment, renewal["id"]).renewal_of_id == final.id
    refused = admin.post(f"{ADMIN}/runs/{run['id']}/undo")
    assert refused.status_code == 422
    assert "was renewed by" in refused.json["details"]["run"]
    assert "got another RA after the run" in refused.json["details"]["run"]


def test_only_holders_of_the_migrate_permission_reach_the_migration(signed_in):
    seed_ra_formula()
    sign_in(signed_in, RINA)  # BCM User
    assert signed_in.get(f"{ADMIN}/manifest").status_code == 403
    assert signed_in.post(f"{ADMIN}/runs/start").status_code == 403
    sign_in(signed_in, RINA, roles=("bcm_admin",))
    sheet = signed_in.get(f"{ADMIN}/manifest")
    assert sheet.status_code == 200
    titles = [cell.value for cell in openpyxl.load_workbook(io.BytesIO(sheet.data))["Manifest"][1]]
    assert titles[:3] == ["File name", "Building ID", "Building name"]
