"""BCP audit trail: admin audit queries, scoped plan activity, Excel/PDF exports, and reminders."""

from io import BytesIO

from openpyxl import load_workbook

from app.models import AuditEvent
from app.services.bcp import audit_report as bcp_audit
from tests.bcp.test_approval import _submit_plan
from tests.conftest import RINA, make_user, sign_in


def test_bcp_audit_trail_admin_scoping_and_exports(client):
    plan1, _signers1, _coord1 = _submit_plan(client)

    # Regular bcm_user cannot access admin audit trail or reports
    assert client.get("/api/admin/audit/events?kind=bcp").status_code == 403
    assert client.get("/api/admin/audit/events.xlsx?kind=bcp").status_code == 403
    assert client.get("/api/admin/audit/events.pdf?kind=bcp").status_code == 403

    # Sign in as Administrator (has admin.audit.view)
    sign_in(client, RINA, roles=("administrator",))

    # Default Sign-in and admin activity view must exclude bcp.* events
    admin_events = client.get("/api/admin/audit/events").json["items"]
    assert all(not row["event"].startswith("bcp.") for row in admin_events)

    # kind=bcp sees BCP activity and resolves org_group onto detail
    res = client.get(f"/api/admin/audit/events?kind=bcp&plan_id={plan1['id']}&per_page=100")
    assert res.status_code == 200
    items = res.json["items"]
    assert items
    assert all(row["target_id"] == plan1["id"] for row in items)
    assert any(row["event"] == "bcp.submitted" for row in items)
    assert all(
        (row.get("detail") or {}).get("org_group") == plan1["group"]["org_group"] for row in items
    )

    # Group filter (signoff)
    signoff = client.get(
        f"/api/admin/audit/events?kind=bcp&plan_id={plan1['id']}&group=signoff"
    ).json["items"]
    assert [row["event"] for row in signoff] == ["bcp.submitted"]

    # Excel workbook export scoped by plan_id
    xlsx_res = client.get(f"/api/admin/audit/events.xlsx?kind=bcp&plan_id={plan1['id']}")
    assert xlsx_res.status_code == 200
    assert (
        xlsx_res.headers["Content-Type"]
        == "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )
    wb = load_workbook(BytesIO(xlsx_res.data))
    assert wb.sheetnames == ["Summary", "Audit Trail"]
    ws_log = wb["Audit Trail"]
    exported_refs = {ws_log.cell(row_idx, 3).value for row_idx in range(5, ws_log.max_row + 1)}
    assert exported_refs == {plan1["ref_no"]}
    # Audit Trail Excel sheet is ordered chronologically (earliest event on top)
    actions = [ws_log.cell(row_idx, 6).value for row_idx in range(5, ws_log.max_row + 1)]
    assert actions[0] == "Created BCP"
    assert actions[-1] == "Submitted for approval"

    # PDF report export scoped by plan_id
    pdf_res = client.get(f"/api/admin/audit/events.pdf?kind=bcp&plan_id={plan1['id']}")
    assert pdf_res.status_code == 200
    assert pdf_res.headers["Content-Type"] == "application/pdf"
    assert pdf_res.data.startswith(b"%PDF")
    assert plan1["ref_no"] in pdf_res.headers["Content-Disposition"]


def test_bcp_plan_activity_endpoints_check_visibility_and_export(client):
    plan, signers, _coord = _submit_plan(client)

    # First pending signer can inspect/export this BCP's activity without admin.audit.view
    first_step = next(s for s in plan["signoffs"] if s["status"] == "pending")
    signer = next(u for code, u in signers.items() if code == first_step["code"])
    sign_in(
        client,
        {"email": signer.email, "name": signer.display_name},
        roles=("bcm_user",),
    )

    res = client.get(f"/api/bcp/plans/{plan['id']}/activity")
    assert res.status_code == 200
    assert any(row["event"] == "bcp.submitted" for row in res.json["items"])

    xlsx = client.get(f"/api/bcp/plans/{plan['id']}/activity.xlsx?group=signoff")
    assert xlsx.status_code == 200
    assert "spreadsheetml" in xlsx.content_type

    pdf = client.get(f"/api/bcp/plans/{plan['id']}/activity.pdf?group=signoff")
    assert pdf.status_code == 200
    assert pdf.content_type == "application/pdf"
    assert pdf.data.startswith(b"%PDF")
    assert plan["ref_no"] in pdf.headers["Content-Disposition"]

    # An unrelated user with bcm_user role cannot read or export another Group's BCP activity
    outsider_person = {"email": "outsider.bcp@example.co.id", "name": "Outsider User"}
    make_user(outsider_person, roles=("bcm_user",))
    sign_in(client, outsider_person, roles=("bcm_user",))
    assert client.get(f"/api/bcp/plans/{plan['id']}/activity").status_code == 403
    assert client.get(f"/api/bcp/plans/{plan['id']}/activity.xlsx").status_code == 403
    assert client.get(f"/api/bcp/plans/{plan['id']}/activity.pdf").status_code == 403


def test_bcp_audit_format_detail_overdue_and_auto_reminder():
    overdue = AuditEvent(
        event="bcp.renewal_notice",
        detail={
            "ref_no": "BCP-2026-0001",
            "kind": "overdue",
            "days_left": -14,
            "renewal_date": "2026-05-01",
        },
    )
    formatted = bcp_audit.format_detail(overdue)
    assert "14 days overdue" in formatted
    assert "due 2026-05-01" in formatted
    assert "-14" not in formatted

    auto_rem = AuditEvent(
        event="bcp.approval_reminded",
        detail={"ref_no": "BCP-2026-0001", "step": "group_head", "auto": True},
    )
    auto_text = bcp_audit.format_detail(auto_rem)
    assert "automatic" in auto_text
    assert "group_head" in auto_text
