"""BIANCA audit trail: audit_events recording, filtering by assessment_id, Excel & PDF reports."""

from io import BytesIO

from openpyxl import load_workbook

from app.extensions import db
from app.models import AuditEvent
from tests.bianca import test_import as workbook
from tests.bianca.periods import made_last_year
from tests.bianca.test_approval import BH, GH, HO, submitted
from tests.conftest import ALAN, RINA, sign_in

client_a = workbook.client_a


def test_bianca_audit_trail_scoping_and_excel_pdf_reports(client_a):
    # Create two distinct BIAs: BIA #1 submitted + edited + exported; BIA #2 draft only
    bia1 = workbook.upload(client_a, workbook.fill(workbook.template(client_a))).json
    update_res = client_a.put(
        f"/api/bianca/assessments/{bia1['id']}",
        json={"group_description": "Updated description for audit diff"},
    )
    assert update_res.status_code == 200
    assert client_a.get(f"/api/bianca/assessments/{bia1['id']}/export").status_code == 200
    assert client_a.get(f"/api/bianca/assessments/{bia1['id']}/report.pdf").status_code == 200

    # BIA #2 (different ref_no & lifecycle), next period's (one BIA a Group a period)
    made_last_year(bia1["id"])
    bia2 = submitted(client_a)
    sign_in(client_a, GH)
    approve_res = client_a.post(
        f"/api/bianca/assessments/{bia2['id']}/approve", json={"note": "OK"}
    )
    assert approve_res.status_code == 200

    # Regular bcm_user cannot access admin audit trail or reports
    assert client_a.get("/api/admin/audit/events?kind=bianca").status_code == 403
    assert client_a.get("/api/admin/audit/events.xlsx?kind=bianca").status_code == 403
    assert client_a.get("/api/admin/audit/events.pdf?kind=bianca").status_code == 403

    # Sign in as Administrator (has admin.audit.view)
    sign_in(client_a, RINA, roles=("administrator",))

    # Default Sign-in/Admin view must exclude bianca.* events
    admin_events = client_a.get("/api/admin/audit/events").json["items"]
    assert all(not row["event"].startswith("bianca.") for row in admin_events)

    # Unscoped BIANCA activity sees both BIAs
    all_bianca = client_a.get("/api/admin/audit/events?kind=bianca&per_page=100").json
    all_target_ids = {row["target_id"] for row in all_bianca["items"]}
    assert {bia1["id"], bia2["id"]}.issubset(all_target_ids)
    assert any(row["event"] == "bianca.updated" for row in all_bianca["items"])
    assert any(row["event"] == "bianca.workbook_exported" for row in all_bianca["items"])
    assert any(row["event"] == "bianca.report_downloaded" for row in all_bianca["items"])
    assert any(row["event"] == "bianca.approved" for row in all_bianca["items"])

    # Scoped by assessment_id (bia1): must ONLY contain bia1 events (no bia2)
    scoped_res = client_a.get(
        f"/api/admin/audit/events?kind=bianca&assessment_id={bia1['id']}&per_page=100"
    )
    assert scoped_res.status_code == 200
    scoped_items = scoped_res.json["items"]
    assert scoped_items
    assert all(row["target_id"] == bia1["id"] for row in scoped_items)

    # Excel report scoped by assessment_id contains ONLY bia1 rows
    xlsx_res = client_a.get(f"/api/admin/audit/events.xlsx?kind=bianca&assessment_id={bia1['id']}")
    assert xlsx_res.status_code == 200
    assert (
        xlsx_res.headers["Content-Type"]
        == "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )
    wb = load_workbook(BytesIO(xlsx_res.data))
    assert wb.sheetnames == ["Summary", "Audit Trail"]
    ws_sum = wb["Summary"]
    sum_values = [
        cell.value for row in ws_sum.iter_rows() for cell in row if cell.value is not None
    ]
    assert "Breakdown by Activity" in sum_values
    assert "Event Code" not in sum_values
    assert any("CIMB Niaga" in str(v) for v in sum_values)
    ws_log = wb["Audit Trail"]
    log_headers = [ws_log.cell(4, c).value for c in range(1, ws_log.max_column + 1)]
    for expected in ("Created at (WIB)", "Task", "Activity", "Status", "Name"):
        assert expected in log_headers
    assert "When" not in log_headers
    assert "Actor" not in log_headers
    assert "Event Code" not in log_headers
    exported_refs = {ws_log.cell(row_idx, 3).value for row_idx in range(5, ws_log.max_row + 1)}
    assert exported_refs == {bia1["ref_no"]}
    assert bia2["ref_no"] not in exported_refs
    # Audit Trail Excel sheet is ordered chronologically (earliest event on top)
    tasks = [ws_log.cell(row_idx, 6).value for row_idx in range(5, ws_log.max_row + 1)]
    activities = [ws_log.cell(row_idx, 7).value for row_idx in range(5, ws_log.max_row + 1)]
    statuses = [ws_log.cell(row_idx, 8).value for row_idx in range(5, ws_log.max_row + 1)]
    assert tasks[0] == "BIA Workbook Import"
    assert activities[0] == "Uploaded BIA Excel workbook"
    assert statuses[0] == "Success"
    assert activities[-1] == "Downloaded BIA PDF report"

    # PDF report scoped by assessment_id produces valid PDF scoped to bia1
    pdf_res = client_a.get(f"/api/admin/audit/events.pdf?kind=bianca&assessment_id={bia1['id']}")
    assert pdf_res.status_code == 200
    assert pdf_res.headers["Content-Type"] == "application/pdf"
    assert pdf_res.data.startswith(b"%PDF")
    assert bia1["ref_no"] in pdf_res.headers["Content-Disposition"]

    # Deleting BIA #1 records bianca.deleted and remains queryable by assessment_id
    sign_in(client_a, ALAN)
    assert client_a.delete(f"/api/bianca/assessments/{bia1['id']}").status_code == 204
    deleted_event = db.session.scalar(
        db.select(AuditEvent).where(
            AuditEvent.event == "bianca.deleted", AuditEvent.target_id == bia1["id"]
        )
    )
    assert deleted_event is not None

    # Group filter + HO unused import clean check
    sign_in(client_a, RINA, roles=("administrator",))
    signoff_only = client_a.get("/api/admin/audit/events?kind=bianca&group=signoff").json["items"]
    assert signoff_only and all(row["target_id"] == bia2["id"] for row in signoff_only)
    assert HO["email"]


def test_bianca_audit_format_detail_overdue_and_email_export():
    from app.services.bianca import audit_report as bianca_audit

    overdue_row = AuditEvent(
        event="bianca.renewal_notice",
        detail={
            "ref_no": "BIA-2026-0009",
            "kind": "overdue",
            "days_left": -12,
            "renewal_date": "2026-05-01",
        },
    )
    formatted = bianca_audit.format_detail(overdue_row)
    assert "12 days overdue" in formatted
    assert "due 2026-05-01" in formatted
    assert "-12" not in formatted

    via_email_row = AuditEvent(
        event="bianca.workbook_exported",
        detail={"ref_no": "BIA-2026-0009", "via": "email"},
    )
    assert "via email" in bianca_audit.format_detail(via_email_row)

    status_row = AuditEvent(
        event="bianca.submitted",
        detail={"ref_no": "BIA-2026-0009", "status_from": "draft", "status_to": "in_approval"},
    )
    assert "Status Draft → In approval" in bianca_audit.format_detail(status_row)


def test_bianca_status_changes_recorded_and_filterable(client_a):
    from app.services.bianca import audit_report as bianca_audit

    # 1. Create -> Draft; Submit -> In approval; Reject -> Draft (Returned); Approve -> Final.
    bia = submitted(client_a)
    bia_id = bia["id"]

    sign_in(client_a, GH)
    assert (
        client_a.post(
            f"/api/bianca/assessments/{bia_id}/reject",
            json={"note": "Need clearer MTD"},
        ).status_code
        == 200
    )

    sign_in(client_a, ALAN)
    assert client_a.post(f"/api/bianca/assessments/{bia_id}/submit").status_code == 200

    for person in (GH, HO, BH):
        sign_in(client_a, person)
        assert (
            client_a.post(
                f"/api/bianca/assessments/{bia_id}/approve",
                json={"note": "Approved"},
            ).status_code
            == 200
        )

    # Also add a legacy row without explicit status/status_to to verify fallback matching.
    db.session.add(
        AuditEvent(
            event="bianca.updated",
            username="alan@example.co.id",
            target_type="bianca_assessments",
            target_id=bia_id,
            detail={"ref_no": bia["ref_no"], "sections": ["ra"]},
        )
    )
    db.session.commit()

    sign_in(client_a, RINA, roles=("administrator",))

    def events_for(status_param: str) -> list[str]:
        res = client_a.get(
            f"/api/bianca/monitoring/assessments/{bia_id}/activity"
            f"?status={status_param}&per_page=100"
        )
        assert res.status_code == 200
        return [row["event"] for row in res.json["items"]]

    changed = events_for("changed")
    assert {"bianca.uploaded", "bianca.submitted", "bianca.rejected", "bianca.finalised"}.issubset(
        changed
    )
    assert "bianca.updated" not in changed

    returned = events_for("returned")
    assert returned == ["bianca.rejected"]

    draft = events_for("draft")
    assert "bianca.uploaded" in draft
    assert "bianca.rejected" in draft
    assert "bianca.updated" in draft
    assert "bianca.finalised" not in draft

    in_app = events_for("in_approval")
    assert "bianca.submitted" in in_app
    assert "bianca.approved" in in_app
    assert "bianca.finalised" not in in_app

    final_events = events_for("final")
    assert final_events == ["bianca.finalised"]

    # Check recorded transition payload & description
    sub_row = db.session.scalar(
        db.select(AuditEvent)
        .where(AuditEvent.target_id == bia_id, AuditEvent.event == "bianca.submitted")
        .order_by(AuditEvent.id.desc())
    )
    assert sub_row is not None and sub_row.detail
    assert sub_row.detail["status_from"] == "draft"
    assert sub_row.detail["status_to"] == "in_approval"
    assert bianca_audit.task_label(sub_row) == "Sign-off Workflow Submission"
    assert bianca_audit.row_status(sub_row) == "Success"
    assert "Status Draft → In approval" in bianca_audit.format_detail(sub_row)
    assert "Next signer:" in bianca_audit.format_detail(sub_row)
    assert "Group Head" in bianca_audit.format_detail(sub_row)

    rej_row = db.session.scalar(
        db.select(AuditEvent)
        .where(AuditEvent.target_id == bia_id, AuditEvent.event == "bianca.rejected")
        .order_by(AuditEvent.id.desc())
    )
    assert rej_row is not None
    assert bianca_audit.task_label(rej_row) == "Revision Return Review — Group Head"
    assert bianca_audit.row_status(rej_row) == "Success"

    # Admin global endpoint accepts ?status= too
    admin_final = client_a.get(
        f"/api/admin/audit/events?kind=bianca&assessment_id={bia_id}&status=final"
    )
    assert admin_final.status_code == 200
    assert [row["event"] for row in admin_final.json["items"]] == ["bianca.finalised"]


def test_bianca_failed_upload_and_email_recorded_with_reason(client_a):
    from app.services.bianca import attachments
    from app.services.bianca import audit_report as bianca_audit

    bia = workbook.upload(client_a, workbook.fill(workbook.template(client_a))).json
    bia_id = bia["id"]

    # 1. Oversized org structure file (> 10 MB) -> 422 AND failed audit row with reason
    oversized = b"%PDF-1.4\n" + b"0" * (attachments.MAX_BYTES + 16)
    big_res = client_a.post(
        f"/api/bianca/assessments/{bia_id}/org-structure",
        data={"file": (BytesIO(oversized), "huge-chart.png")},
        content_type="multipart/form-data",
    )
    assert big_res.status_code == 422

    # 2. Unsupported file content -> 422 AND failed audit row
    bad_res = client_a.post(
        f"/api/bianca/assessments/{bia_id}/org-structure",
        data={"file": (BytesIO(b"MZ_NOT_ALLOWED"), "bad.exe")},
        content_type="multipart/form-data",
    )
    assert bad_res.status_code == 422

    # 2b. Submitting without organisation structure -> 422 AND failed submit audit row with reason
    fail_submit_res = client_a.post(f"/api/bianca/assessments/{bia_id}/submit")
    assert fail_submit_res.status_code == 422

    # 3. Manual reminder without active SMTP -> failed email audit row with reason
    made_last_year(bia_id)
    sub_bia = submitted(client_a)
    sign_in(client_a, RINA, roles=("administrator",))
    nudge_res = client_a.post(f"/api/bianca/assessments/{sub_bia['id']}/nudge")
    assert nudge_res.status_code == 200

    failed_upload_res = client_a.get(
        f"/api/admin/audit/events?kind=bianca&assessment_id={bia_id}&status=failed"
    )
    assert failed_upload_res.status_code == 200
    failed_items = failed_upload_res.json["items"]
    assert len(failed_items) == 3
    assert [row["event"] for row in failed_items][0] == "bianca.submitted"
    assert sum(1 for row in failed_items if row["event"] == "bianca.attached") == 2
    reasons = [row["detail"]["error"] for row in failed_items]
    assert any("10 MB" in reason for reason in reasons)
    assert any("organisation structure" in reason.lower() for reason in reasons)

    attached_failed = db.session.scalar(
        db.select(AuditEvent)
        .where(AuditEvent.target_id == bia_id, AuditEvent.event == "bianca.attached")
        .order_by(AuditEvent.id.desc())
    )
    assert attached_failed is not None
    assert bianca_audit.row_status(attached_failed) == "Failed"
    assert "Reason:" in bianca_audit.format_detail(attached_failed)

    failed_mail_res = client_a.get(
        f"/api/admin/audit/events?kind=bianca&assessment_id={sub_bia['id']}&status=failed"
    )
    assert failed_mail_res.status_code == 200
    mail_items = failed_mail_res.json["items"]
    assert any(row["event"] in ("bianca.nudged", "bianca.email_failed") for row in mail_items)
    email_failed_row = db.session.scalar(
        db.select(AuditEvent)
        .where(AuditEvent.target_id == sub_bia["id"], AuditEvent.event == "bianca.email_failed")
        .order_by(AuditEvent.id.desc())
    )
    assert email_failed_row is not None
    assert bianca_audit.row_status(email_failed_row) == "Failed"
    assert "Email Notification Delivery" in bianca_audit.task_label(email_failed_row)
    assert "Reason:" in bianca_audit.format_detail(email_failed_row)
