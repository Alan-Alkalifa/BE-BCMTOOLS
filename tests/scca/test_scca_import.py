"""Upload Excel (the BCM Tools template) and Administration > SCCA migration."""

import io
import json
from datetime import timedelta

import openpyxl
import pytest

from app.extensions import db
from app.models import (
    Application,
    SccaAssessment,
    SccaAttachment,
    SccaMigrationRun,
)
from app.services.scca import imports, migration, reports
from app.services.scca.formula import active_version
from app.services.scca.workdays import local_today
from tests.conftest import ALAN, RINA, sign_in
from tests.scca.scca_seed import give_final
from tests.scca.test_scca_reports import create_sample

PREVIEW = "/api/scca/imports/preview"
IMPORT = "/api/scca/imports"
ADMIN = "/api/admin/scca-migration"
BOSS = {"email": "boss@example.co.id", "name": "Boss Admin"}
NEW = {
    "application_code": "CCNEW",
    "application_name": "CC New",
    "assessment_reason": "new_application",
}


def edit(data: bytes, cells: dict | None = None, drop: tuple = ()) -> bytes:
    """The workbook with `cells` ((sheet, ref) -> value) changed and `drop` sheets removed."""
    book = openpyxl.load_workbook(io.BytesIO(data))
    for (sheet, ref), value in (cells or {}).items():
        book[sheet][ref] = value
    for name in drop:
        del book[name]
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


@pytest.fixture
def workbook(signed_in) -> bytes:
    """The sample SCCA as its exported workbook; the SCCA itself is removed again, so the
    workbook is all that is left of it (its linked applications keep their final SCCAs)."""
    assessment = db.session.get(SccaAssessment, create_sample(signed_in))
    data = reports.build_excel(assessment)
    application = assessment.application
    db.session.delete(assessment)
    db.session.flush()
    db.session.delete(application)
    db.session.commit()
    return data


def post(client, path: str, data: bytes, options: dict | None = None, name: str = "scca.xlsx"):
    return client.post(
        path,
        data={"file": (io.BytesIO(data), name), "options": json.dumps(options or {})},
        content_type="multipart/form-data",
    )


# --- a user's upload -------------------------------------------------------------------------


def test_the_exported_workbook_reads_back_as_the_same_scca(signed_in, workbook):
    preview = post(signed_in, PREVIEW, workbook).json
    assert preview["can_import"] is True and preview["errors"] == 0
    assert preview["ratings"] == {"read": 18, "total": 18, "missing": [], "unjustified": []}
    assert preview["result"]["computed_category"] == "Critical"
    assert [row["status"] for row in preview["interdependencies"]] == ["ready"] * 4

    created = post(signed_in, IMPORT, workbook, NEW)
    assert created.status_code == 201, created.json
    body = created.json
    assert body["status"] == "draft" and body["migrated"] is None
    assert body["application_code"] == "CCNEW"
    assert body["result"]["final_category"] == "Critical"
    assert len(body["answers"]) == 18 and body["answers"][0]["justification"] == "Because C1"
    assert body["country"] == "Indonesia" and body["customer_facing"] is True
    kinds = {row["kind"]: row for row in body["recovery_values"]}
    assert kinds["current_it"]["rto"] == "2" and kinds["current_it"]["availability_sla"] == "99.5"
    assert kinds["final"]["dr_capacity"] == "50% - 50%"
    # Each A3 row is linked to its application and takes the values of its final SCCA.
    links = body["interdependencies"]
    assert [row["application_code"] for row in links] == ["OCTO", "VBT", "CIMBONE", "SIBS"]
    assert all(row["source"] is not None for row in links)
    assert links[0]["workaround"].startswith("Customer can still reach")


def test_only_the_bcm_tools_template_of_the_current_version_is_taken(signed_in, workbook):
    template = signed_in.get("/api/scca/imports/template")
    assert template.status_code == 200
    assert "SCCA_Upload-template_V4.2" in template.headers["Content-Disposition"]
    empty = post(signed_in, PREVIEW, template.data).json
    assert empty["ratings"]["read"] == 0
    assert any("Assessment date: required" in p["message"] for p in empty["problems"])

    plain = post(signed_in, PREVIEW, edit(workbook, drop=("SCCA details",)))
    assert plain.status_code == 422
    assert "isn't the BCM Tools SCCA template" in plain.json["details"]["file"]
    other = edit(workbook, {("SCCA details", "B8"): "V3.0"})
    assert "for configuration V3.0" in post(signed_in, PREVIEW, other).json["details"]["file"]
    moved = edit(workbook, {("SCC_Rating", "B12"): "X1"})
    assert "layout was changed" in post(signed_in, PREVIEW, moved).json["details"]["file"]
    assert post(signed_in, PREVIEW, b"not a workbook").status_code == 422
    assert signed_in.post(PREVIEW).json["details"] == {"file": "Choose the workbook (.xlsx)."}


def test_wrong_values_are_named_with_their_cell_and_never_corrected_silently(signed_in, workbook):
    tomorrow = local_today() + timedelta(days=1)
    bad = edit(
        workbook,
        {
            ("SCC_Rating", "E12"): "Very high",
            ("SCC_Rating", "C3"): tomorrow,
            ("SCC_Result", "P21"): "soon",
            ("SCC_Result", "Q26"): "4 jam",
            ("SCC_Result", "N29"): "Mainframe",
            ("SCC_Rating", "F13"): None,
        },
    )
    preview = post(signed_in, PREVIEW, bad).json
    assert preview["can_import"] is False
    errors = {
        (p["sheet"], p["cell"]): p["message"] for p in preview["problems"] if p["level"] == "error"
    }
    assert "is not a rating" in errors[("SCC_Rating", "E12")]
    assert "future" in errors[("SCC_Rating", "C3")]
    assert '"soon" is not one of' in errors[("SCC_Result", "P21")]
    assert "Deployment model" in errors[("SCC_Result", "N29")]
    assert ("SCC_Result", "Q26") not in errors  # "4 jam" reads as 4 hours
    warnings = [p["message"] for p in preview["problems"] if p["level"] == "warning"]
    assert any("1 question not rated (C1)" in message for message in warnings)
    assert any("Justification missing: C2" in message for message in warnings)

    refused = post(signed_in, IMPORT, bad, NEW)
    assert refused.status_code == 422 and "[SCC_Rating E12]" in refused.json["details"]["file"]
    assert db.session.scalar(db.select(db.func.count(SccaAssessment.id))) == 4  # the finals


def test_an_a3_row_that_cant_be_linked_is_left_out_and_listed(signed_in, workbook):
    db.session.add(Application(application_code="NOFIN", application_name="No Final Yet"))
    db.session.commit()
    changed = edit(
        workbook,
        {("A3 Interdependency", "B9"): "No Final Yet", ("A3 Interdependency", "B10"): "Unknown"},
    )
    preview = post(signed_in, PREVIEW, changed).json
    left = {row["name"]: row["reason"] for row in preview["interdependencies"] if row["reason"]}
    assert "no final SCCA yet" in left["No Final Yet"]
    assert left["Unknown"] == "Not in the application list."
    assert preview["can_import"] is True
    body = post(signed_in, IMPORT, changed, NEW).json
    assert [row["application_code"] for row in body["interdependencies"]] == ["CIMBONE", "SIBS"]


def test_the_template_replaces_an_open_drafts_content(signed_in, workbook):
    draft = post(signed_in, IMPORT, workbook, NEW).json
    path = f"/api/scca/assessments/{draft['id']}/import"
    changed = edit(workbook, {("SCC_Rating", "E12"): "1.Insignificant", ("SCC_Rating", "C1"): "X"})
    preview = post(signed_in, f"{path}/preview", changed).json
    assert any("not CC New" in p["message"] for p in preview["problems"])
    body = post(signed_in, path, changed).json
    assert body["answers"][0]["rating"] == 1
    assert body["application_name"] == "CC New"  # the application stays

    sign_in(signed_in, RINA)
    assert post(signed_in, path, changed).status_code == 403
    sign_in(signed_in, RINA, roles=("viewer",))
    assert post(signed_in, IMPORT, workbook, NEW).status_code == 403
    assert signed_in.get("/api/scca/imports/template").status_code == 403


# --- administrator migration -----------------------------------------------------------------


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


@pytest.fixture
def admin(signed_in, workbook, outbox):
    sign_in(signed_in, BOSS, roles=("administrator",))
    return signed_in


def old(workbook: bytes, **cells) -> bytes:
    """The sample as signed in March 2024 (no SCCA details sheet: a workbook filled by hand)."""
    from datetime import datetime

    return edit(
        workbook,
        {
            ("SCC_Rating", "C3"): datetime(2024, 3, 4),
            **{tuple(k.split("!")): v for k, v in cells.items()},
        },
        drop=("SCCA details",),
    )


def test_a_signed_workbook_becomes_a_final_scca_marked_migrated(admin, workbook, outbox):
    files = {
        "cc-omni-2024.xlsx": old(workbook),
        "cc-omni-draft.xlsx": edit(
            old(workbook), {("SCC_Rating", "E12"): None, ("SCC_Rating", "C1"): "CC Second"}
        ),
        "no-code.xlsx": edit(old(workbook), {("SCC_Rating", "C1"): "Somewhere Else"}),
        "notes.xlsx": b"not a workbook",
    }
    rows = [
        {"file": "cc-omni-2024.xlsx", "application_code": "CCOMNI", "approved_on": "20-Mar-2024"},
        {"file": "cc-omni-draft.xlsx", "application_code": "CC2", "approved_on": "20-Mar-2024"},
    ]
    preview = upload(admin, f"{ADMIN}/preview", files, rows).json
    by_file = {item["file"]: item for item in preview["items"]}
    assert preview["counts"] == {
        "total": 4,
        "ready": 2,
        "final": 1,
        "draft": 1,
        "record": 0,
        "blocked": 1,
        "skipped": 0,
        "unreadable": 1,
        "new_applications": 2,
    }
    assert by_file["cc-omni-2024.xlsx"]["outcome"] == "final"
    assert by_file["cc-omni-2024.xlsx"]["application"]["new"] is True
    assert by_file["cc-omni-draft.xlsx"]["reasons"] == ["1 of 18 questions not rated."]
    assert "application code in the manifest" in by_file["no-code.xlsx"]["message"]
    assert db.session.scalar(db.select(db.func.count(SccaMigrationRun.id))) == 0
    report = upload(admin, f"{ADMIN}/preview?format=xlsx", files, rows)
    assert openpyxl.load_workbook(io.BytesIO(report.data))["Dry run"]["B2"].value == "ready"

    done = upload(admin, f"{ADMIN}/runs", files, rows)
    assert done.status_code == 201, done.json
    run = done.json
    assert (run["imported"], run["skipped"], run["failed"]) == (2, 2, 0)
    items = {item["file"]: item for item in run["items"]}
    final = db.session.get(SccaAssessment, items["cc-omni-2024.xlsx"]["id"])
    assert (final.status, final.ref_no, final.final_category) == (
        "final",
        "SCCA-2024-0001",
        "Critical",
    )
    assert final.migrated_at is not None and str(final.approved_outside_on) == "2024-03-20"
    assert str(final.due_date) == "2026-03-04" and final.assessment_reason == "new_application"
    assert final.application_owner == "Alan Alkalifa"
    steps = {row.role: row for row in final.signoffs}
    assert steps["app_owner_d1"].name == "Lusiana Saleh"
    assert steps["app_owner_d1"].status == "approved"
    assert steps["app_owner_d1"].decision_note == "Approved outside BCM Tools"
    assert steps["bcm_reviewer"].skipped is True  # no box on the form
    application = final.application
    assert (application.is_active, application.category, application.rto_hours) == (
        True,
        "Critical",
        "2",
    )
    assert application.final_assessment_id == final.id
    # The links came last, from the final SCCAs of the linked applications.
    assert items["cc-omni-2024.xlsx"]["links"] == {"saved": 4, "left_out": [], "without_final": []}
    attachment = db.session.scalars(
        db.select(SccaAttachment).filter_by(assessment_id=final.id)
    ).one()
    assert attachment.purpose == "migration_source" and attachment.filename == "cc-omni-2024.xlsx"
    assert outbox == []  # nobody is emailed by a migration

    detail = admin.get(f"/api/scca/assessments/{final.id}").json
    assert detail["migrated"]["approved_outside_on"] == "2024-03-20"
    assert detail["migrated"]["workbook"]["filename"] == "cc-omni-2024.xlsx"
    listed = admin.get("/api/scca/assessments").json["items"]
    assert {row["ref_no"]: row["migrated"] for row in listed}["SCCA-2024-0001"] is True
    stamp = next(
        s.stamp for s in reports.build_report_data(final).signoffs if s.role == "app_owner_d1"
    )
    assert stamp == "Approved outside BCM Tools 20-Mar-2024 (signed workbook)"
    assert admin.get(f"/api/scca/assessments/{final.id}/report.pdf").status_code == 200

    draft = db.session.get(SccaAssessment, items["cc-omni-draft.xlsx"]["id"])
    assert draft.status == "draft" and draft.migrated_at is not None
    assert draft.application.application_code == "CC2"

    # The same workbooks again: already there.
    again = upload(
        admin, f"{ADMIN}/preview", {"cc-omni-2024.xlsx": files["cc-omni-2024.xlsx"]}, rows
    ).json
    assert again["items"][0]["state"] == "skipped"
    assert "Already in BCM Tools: SCCA-2024-0001" in again["items"][0]["message"]


def test_a_later_workbook_of_the_application_is_its_annual_review(admin, workbook):
    from datetime import datetime

    files = {
        "b-2026.xlsx": edit(old(workbook), {("SCC_Rating", "C3"): datetime(2026, 2, 2)}),
        "a-2024.xlsx": old(workbook),
    }
    rows = [
        {"file": "a-2024.xlsx", "application_code": "CCOMNI", "approved_on": "20-Mar-2024"},
        {
            "file": "b-2026.xlsx",
            "application_code": "CCOMNI",
            "approved_on": "10-Feb-2026",
            "due_date": "01-Feb-2027",
        },
    ]
    run = upload(admin, f"{ADMIN}/runs", files, rows).json
    first, second = (
        db.session.get(SccaAssessment, next(i["id"] for i in run["items"] if i["file"] == name))
        for name in ("a-2024.xlsx", "b-2026.xlsx")
    )
    assert (first.assessment_reason, second.assessment_reason) == (
        "new_application",
        "annual_review",
    )
    assert second.renewal_of_id == first.id and str(second.due_date) == "2027-02-01"
    assert second.application.final_assessment_id == second.id
    assert second.ref_no == "SCCA-2026-0001"


def test_an_older_form_is_kept_as_a_record(admin, workbook):
    older = edit(old(workbook), {("SCC_Rating", "B12"): "Q1"})
    blocked = upload(
        admin,
        f"{ADMIN}/preview",
        {"v3.xlsx": older},
        [{"file": "v3.xlsx", "application_code": "CCOMNI"}],
    ).json
    assert blocked["items"][0]["state"] == "blocked"
    assert "Final category" in blocked["items"][0]["message"]
    rows = [
        {
            "file": "v3.xlsx",
            "application_code": "CCOMNI",
            "final_category": "Very Important",
            "rto": "4 hours",
            "rpo": "LDB",
        }
    ]
    run = upload(admin, f"{ADMIN}/runs", {"v3.xlsx": older}, rows).json
    assert run["items"][0]["outcome"] == "record"
    record = db.session.get(SccaAssessment, run["items"][0]["id"])
    assert (record.status, record.record_only, record.final_category) == (
        "final",
        True,
        "Very Important",
    )
    assert record.answers == [] and str(record.approved_outside_on) == "2024-03-04"
    application = record.application
    assert (application.category, application.rto_hours, application.rpo) == (
        "Very Important",
        "4",
        "LDB",
    )
    detail = admin.get(f"/api/scca/assessments/{record.id}")
    assert detail.status_code == 200 and detail.json["migrated"]["record_only"] is True
    assert admin.get("/api/scca/monitoring/register").status_code == 200


def test_a_run_goes_in_parts_and_can_be_undone(admin, workbook):
    rows = [{"file": "a.xlsx", "application_code": "CCOMNI", "approved_on": "20-Mar-2024"}]
    run = admin.post(f"{ADMIN}/runs/start").json
    assert run["finished"] is False
    added = upload(admin, f"{ADMIN}/runs/{run['id']}/files", {"a.xlsx": old(workbook)}, rows).json
    assert added["items"][0]["state"] == "imported" and "pending_links" not in added["items"][0]
    done = admin.post(f"{ADMIN}/runs/{run['id']}/finish").json
    assert done["finished"] is True and done["imported"] == 1 and done["can_undo"] is True
    assert done["items"][0]["links"]["saved"] == 4
    assert admin.post(f"{ADMIN}/runs/{run['id']}/finish").status_code == 422
    assert admin.get(f"{ADMIN}/runs").json["items"][0]["id"] == run["id"]

    undone = admin.post(f"{ADMIN}/runs/{run['id']}/undo")
    assert undone.status_code == 200, undone.json
    assert undone.json["undone_at"] and undone.json["can_undo"] is False
    assert db.session.get(SccaAssessment, done["items"][0]["id"]) is None
    assert (
        db.session.scalars(db.select(Application).filter_by(application_code="CCOMNI")).first()
        is None
    )
    assert db.session.scalar(db.select(db.func.count(SccaAttachment.id))) == 0
    assert admin.post(f"{ADMIN}/runs/{run['id']}/undo").status_code == 422


def test_a_run_that_was_built_on_cant_be_undone(admin, workbook):
    rows = [{"file": "a.xlsx", "application_code": "CCOMNI", "approved_on": "20-Mar-2024"}]
    run = upload(admin, f"{ADMIN}/runs", {"a.xlsx": old(workbook)}, rows).json
    final = db.session.get(SccaAssessment, run["items"][0]["id"])
    give_final(final.application)  # a newer SCCA of the application
    renewal = db.session.scalars(
        db.select(SccaAssessment).order_by(SccaAssessment.id.desc())
    ).first()
    renewal.renewal_of_id = final.id
    db.session.commit()
    refused = admin.post(f"{ADMIN}/runs/{run['id']}/undo")
    assert refused.status_code == 422 and "was renewed by" in refused.json["details"]["run"]


def test_only_holders_of_the_migrate_permission_reach_the_migration(signed_in):
    sign_in(signed_in, ALAN)  # BCM User
    assert signed_in.get(f"{ADMIN}/manifest").status_code == 403
    assert signed_in.post(f"{ADMIN}/runs/start").status_code == 403
    sign_in(signed_in, BOSS, roles=("bcm_admin",))
    sheet = signed_in.get(f"{ADMIN}/manifest")
    assert sheet.status_code == 200
    titles = [cell.value for cell in openpyxl.load_workbook(io.BytesIO(sheet.data))["Manifest"][1]]
    assert titles[:3] == ["File name", "Application code", "Application name"]


def test_the_template_carries_the_header_of_the_picked_application(signed_in, workbook):
    post(signed_in, IMPORT, workbook, NEW)
    application = db.session.scalars(
        db.select(Application).filter_by(application_code="CCNEW")
    ).one()
    data = signed_in.get(f"/api/scca/imports/template?application_id={application.id}").data
    read = imports.read_workbook(data, active_version())
    assert read.is_template and read.application_code == "CCNEW"
    assert read.header["application_name"] == "CC New" and read.header["country"] == "Indonesia"
    assert read.answers == [] and read.header["assessment_date"] is None
