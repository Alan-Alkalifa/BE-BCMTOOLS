"""Every SCCA export holds the same rows, in the same order and with the same values, as the
list or record on screen it comes from.

The demo seed (`flask scca seed-demo`) gives every case at once: renewals in each bucket,
rejected drafts (Need revision and In revision), escalated approvals, approval history and
final SCCAs with interdependencies. Each Excel export is read back and compared, cell by cell,
with the JSON list for the same filters and sort, mapped here from what the screen shows (not
from the export's own column code). The final SCCA reports (PDF and Excel) are compared with
the record.
"""

import io

import openpyxl
import pytest
from pypdf import PdfReader

from app.services.scca import demo
from tests.conftest import ALAN, sign_in

BUCKETS = {"overdue": "Overdue", "due_30": "Due in 30 days", "due_90": "Due in 31–90 days"}
LEVELS = {"ok": "On time", "reminder": "Reminder due", "escalated": "Escalated"}
ROLES = {"assessor": "Assessor", "contributor": "Contributor", "directorate": "Directorate (view)"}


@pytest.fixture
def seeded(signed_in):
    demo.seed(ALAN["email"], "Demo-Check-2026-x")
    return signed_in


# --- helpers -----------------------------------------------------------------------------------


def day(value):
    return (value or "")[:10] or None


def status_text(item):
    """The status as the screen badge reads it: Need revision / In revision for a rejected
    draft, otherwise the status."""
    if not item:
        return None
    if item.get("revision_state"):
        return item["revision_state"].replace("_", " ")
    return (item.get("status") or "").replace("_", " ") or None


def clean(value):
    return None if value == "" else value


def read_export(response):
    """(header, rows, title lines) of one of the list exports."""
    assert response.status_code == 200, response.status_code
    assert response.mimetype == "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    sheet = openpyxl.load_workbook(io.BytesIO(response.data)).active
    lines = list(sheet.iter_rows(values_only=True))
    header = list(lines[4])
    rows = [[clean(value) for value in line] for line in lines[5:]]
    return header, rows, [line[0] for line in lines[:3]]


def all_items(client, url, params):
    items, page = [], 1
    while True:
        body = client.get(url, query_string={**params, "page": page, "per_page": 100}).json
        items += body["items"]
        if page >= body["pages"]:
            return items
        page += 1


def assert_export_matches(client, list_url, export_url, params, header, expected_row):
    items = all_items(client, list_url, params)
    got_header, rows, lines = read_export(client.get(export_url, query_string=params))
    assert got_header == header
    assert lines[2].endswith(f"· {len(items)} rows"), lines[2]
    assert rows == [[clean(value) for value in expected_row(item)] for item in items], params
    return items


# --- Monitoring ----------------------------------------------------------------------------------

REGISTER = [
    "Application name", "Application code", "Directorate", "Sub directorate", "Department",
    "Category", "Latest final SCCA ref. no.", "Latest final SCCA date", "Renewal date",
    "Status", "Current approval step", "Assessor", "Contributor", "SCCAs",
]  # fmt: skip


def register_row(r):
    final, opened = r["latest_final"] or {}, r["open"]
    return [
        r["application_name"], r["application_code"], r["directorate"], r["sub_directorate"],
        r["department"], r["category"], final.get("ref_no"), day(final.get("finalised_at")),
        r["renewal_date"], status_text(opened), (opened or {}).get("pending_step"),
        r["assessor"], r["contributor"], r["scca_count"],
    ]  # fmt: skip


@pytest.mark.parametrize(
    "params",
    [
        {},
        {"status": "final"},
        {"status": "draft"},
        {"status": "need_revision"},
        {"status": "in_revision"},
        {"status": "waiting_submission"},
        {"status": "in_approval"},
        {"status": "escalated"},
        {"status": "overdue"},
        {"category": "Critical"},
        {"q": "bank"},
        {"sort": "renewal_date", "dir": "asc"},
        {"sort": "application_name", "dir": "desc"},
        {"sort": "scca_count", "dir": "desc"},
    ],
)
def test_register_export_matches_the_register(seeded, params):
    sign_in(seeded, ALAN, roles=["bcm_admin"])
    items = assert_export_matches(
        seeded,
        "/api/scca/monitoring/register",
        "/api/scca/monitoring/register.xlsx",
        params,
        REGISTER,
        register_row,
    )
    if not params:
        assert len(items) == 18


RENEWALS = [
    "Application name", "Application code", "Directorate", "Sub directorate", "Department",
    "Category", "Latest final SCCA ref. no.", "Latest final SCCA date", "Renewal date", "Due",
    "Days left", "Assessor", "Contributor", "Renewal status", "Renewal SCCA ref. no.",
    "Current renewal step",
]  # fmt: skip


def renewal_row(r):
    renewal = r["renewal"]
    return [
        r["application_name"], r["application_code"], r["directorate"], r["sub_directorate"],
        r["department"], r["category"], r["last_final"]["ref_no"],
        day(r["last_final"]["finalised_at"]), r["renewal_date"], BUCKETS[r["bucket"]],
        r["days_left"], r["assessor"], r["contributor"],
        status_text(renewal) if renewal else "not started",
        (renewal or {}).get("ref_no"), (renewal or {}).get("pending_step"),
    ]  # fmt: skip


@pytest.mark.parametrize(
    "params",
    [
        {},
        {"bucket": "overdue"},
        {"bucket": "due_30"},
        {"bucket": "due_90"},
        {"category": "Critical"},
        {"sort": "application_name", "dir": "desc"},
        {"bucket": "due_90", "sort": "renewal_date", "dir": "desc"},
    ],
)
def test_renewals_export_matches_the_renewals_list(seeded, params):
    sign_in(seeded, ALAN, roles=["bcm_admin"])
    items = assert_export_matches(
        seeded,
        "/api/scca/monitoring/renewals",
        "/api/scca/monitoring/renewals.xlsx",
        params,
        RENEWALS,
        renewal_row,
    )
    if "bucket" in params:
        assert items and {row["bucket"] for row in items} == {params["bucket"]}
        title = read_export(seeded.get("/api/scca/monitoring/renewals.xlsx", query_string=params))[
            2
        ]
        assert f"Due: {BUCKETS[params['bucket']]}" in title[1]


BOTTLENECKS = [
    "Application name", "SCCA ref. no.", "Current approval step", "Approver", "Status",
    "Assess since", "Assess days", "Reminders sent", "Escalated on", "Working days in approval",
]  # fmt: skip


def bottleneck_row(r):
    return [
        r["application_name"], r["ref_no"], r["step_title"], r["approver"], LEVELS[r["level"]],
        day(r["waiting_since"]), r["working_days_waiting"], r["reminders_sent"],
        day(r["escalated_at"]), r["working_days_in_approval"],
    ]  # fmt: skip


@pytest.mark.parametrize(
    "params", [{}, {"sort": "working_days_waiting", "dir": "asc"}, {"category": "Important"}]
)
def test_bottlenecks_export_matches_the_list(seeded, params):
    sign_in(seeded, ALAN, roles=["bcm_admin"])
    assert_export_matches(
        seeded,
        "/api/scca/monitoring/bottlenecks",
        "/api/scca/monitoring/bottlenecks.xlsx",
        params,
        BOTTLENECKS,
        bottleneck_row,
    )


APPLICATION_SCCAS = [
    "SCCA ref. no.", "Active", "Reason", "Status", "Assessment date", "Final date", "Category",
    "Renewal date", "Assessor", "Contributor", "Renews from",
]  # fmt: skip


def application_scca_row(r):
    mark = {"current": "Active", "replaced": "Inactive"}.get(r.get("mark"))
    return [
        r["ref_no"], mark, r["reason"], status_text(r), r["assessment_date"],
        day(r["finalised_at"]), r["category"], r["due_date"], r["assessor"], r["contributor"],
        (r["renews"] or {}).get("ref_no"),
    ]  # fmt: skip


def test_application_sccas_export_matches_each_applications_history(seeded):
    """Register > SCCA(s): the history of every application."""
    sign_in(seeded, ALAN, roles=["bcm_admin"])
    keys = [row["key"] for row in all_items(seeded, "/api/scca/monitoring/register", {})]
    assert len(keys) == 18
    for key in keys:
        items = assert_export_matches(
            seeded,
            "/api/scca/monitoring/application-sccas",
            "/api/scca/monitoring/application-sccas.xlsx",
            {"key": key},
            APPLICATION_SCCAS,
            application_scca_row,
        )
        assert items, key


# --- Manage --------------------------------------------------------------------------------------

MANAGE = [
    "Current SCCA ref. no.", "Application name", "Application code", "Status",
    "Assessment reason", "Renews SCCA ref. no.", "My role", "Assessor", "Category so far",
    "Renewal date", "Next step", "Last saved",
]  # fmt: skip


def manage_row(r):
    return [
        r["ref_no"], r["application_name"], r["application_code"], status_text(r),
        (r["assessment_reason"] or "").replace("_", " "), (r["renewal_of"] or {}).get("ref_no"),
        ROLES.get(r["my_role"] or "assessor", r["my_role"]), r["assessor"] or r["created_by"],
        r["final_category"] or r["computed_category"], r["due_date"], r["next_step"],
        day(r["updated_at"]),
    ]  # fmt: skip


@pytest.mark.parametrize(
    "params",
    [
        {},
        {"category": "Critical"},
        {"reason": "annual_review"},
        {"q": "DEMO"},
        {"sort": "application_name", "dir": "asc"},
        {"sort": "updated_at", "dir": "desc"},
    ],
)
@pytest.mark.parametrize("roles", [None, ["bcm_admin"]])
def test_manage_export_matches_my_drafts(seeded, params, roles):
    """Manage lists my drafts (mine=1, status=draft), as the page asks."""
    sign_in(seeded, ALAN, roles=roles)
    query = {"mine": "1", "status": "draft", **params}
    items = assert_export_matches(
        seeded,
        "/api/scca/assessments",
        "/api/scca/assessments/export.xlsx",
        query,
        MANAGE,
        manage_row,
    )
    if not params:
        assert items
        assert {"need revision", "in revision"} & {status_text(row) for row in items}


# --- Approval ------------------------------------------------------------------------------------

INBOX = [
    "Application name", "SCCA ref. no.", "Category", "My step", "Submitted date",
    "Submitted by", "Status", "Assess days", "Reminders sent",
]  # fmt: skip


def inbox_row(r):
    return [
        r["application_name"], r["ref_no"], r["category"], r["step_title"],
        day(r["submitted_at"]), r["submitted_by"], LEVELS[r["level"]],
        r["working_days_waiting"], r["reminders_sent"],
    ]  # fmt: skip


@pytest.mark.parametrize(
    "params", [{}, {"sort": "working_days_waiting", "dir": "asc"}, {"sort": "application_name"}]
)
def test_inbox_export_matches_my_inbox(seeded, params):
    sign_in(seeded, ALAN)
    items = assert_export_matches(
        seeded,
        "/api/scca/approvals/inbox",
        "/api/scca/approvals/inbox.xlsx",
        params,
        INBOX,
        inbox_row,
    )
    assert len(items) == 2


HISTORY = [
    "Decided on", "Application name", "SCCA ref. no.", "Category", "Approval step",
    "Decision", "By", "Note", "Status now",
]  # fmt: skip


def history_row(r):
    return [
        (r["at"] or "")[:19].replace("T", " ") or None, r["application_name"], r["ref_no"],
        r["category"], r["step_title"], r["decision"], r["by"], r["note"],
        status_text({"status": r["status_now"], "revision_state": r.get("revision_state")}),
    ]  # fmt: skip


@pytest.mark.parametrize(
    "params",
    [
        {},
        {"decision": "approved"},
        {"decision": "reassigned"},
        {"q": "DEMO-MOB"},
        {"category": "Critical"},
        {"from": "2020-01-01", "to": "2099-12-31"},
    ],
)
def test_history_export_matches_my_history(seeded, params):
    sign_in(seeded, ALAN)
    assert_export_matches(
        seeded,
        "/api/scca/approvals/history",
        "/api/scca/approvals/history.xlsx",
        params,
        HISTORY,
        history_row,
    )


def test_history_status_now_reads_need_revision_for_a_rejected_draft(seeded):
    """A draft I rejected reads Need revision (or In revision) in My history and its export,
    as everywhere else, not just "draft"."""
    from app.extensions import db
    from app.models import SccaAssessment, User
    from app.services.scca import revision

    sign_in(seeded, ALAN)
    alan = db.session.scalars(db.select(User).filter_by(email=ALAN["email"])).one()
    items = all_items(seeded, "/api/scca/approvals/history", {})
    for row in items:
        scca = db.session.get(SccaAssessment, row["id"])
        assert row["revision_state"] == revision.state(scca), row["ref_no"]
    assert alan  # the history belongs to Alan
    drafts = [row for row in items if row["status_now"] == "draft"]
    assert all(row["revision_state"] for row in drafts if row["kind"] == "rejected")


BOARD = [
    "Application name", "SCCA ref. no.", "Category", "Current approval step", "Approver",
    "Status", "Assess since", "Assess days", "Reminders sent", "Escalated on",
]  # fmt: skip


def board_row(r):
    return [
        r["application_name"], r["ref_no"], r["category"], r["step_title"], r["approver"],
        LEVELS[r["level"]], day(r["waiting_since"]), r["working_days_waiting"],
        r["reminders_sent"], day(r["escalated_at"]),
    ]  # fmt: skip


@pytest.mark.parametrize(
    "params",
    [
        {},
        {"level": "escalated"},
        {"level": "ok"},
        {"step": "bcm_reviewer"},
        {"category": "Important"},
        {"sort": "application_name", "dir": "asc"},
        {"sort": "working_days_waiting", "dir": "desc"},
    ],
)
def test_board_export_matches_the_bcm_board(seeded, params):
    sign_in(seeded, ALAN, roles=["bcm_admin"])
    assert_export_matches(
        seeded,
        "/api/scca/approvals/board",
        "/api/scca/approvals/board.xlsx",
        params,
        BOARD,
        board_row,
    )


# --- Final SCCA reports --------------------------------------------------------------------------


def finals(client):
    sign_in(client, ALAN, roles=["bcm_admin"])
    rows = all_items(client, "/api/scca/assessments", {"status": "final"})
    assert len(rows) >= 10
    return [client.get(f"/api/scca/assessments/{row['id']}").json for row in rows]


def test_final_scca_excel_report_matches_the_record(seeded):
    for record in finals(seeded):
        response = seeded.get(f"/api/scca/assessments/{record['id']}/report.xlsx")
        assert response.status_code == 200, record["ref_no"]
        book = openpyxl.load_workbook(io.BytesIO(response.data), data_only=True)
        ref = record["ref_no"]

        details = {
            row[0]: row[1] for row in book["SCCA details"].iter_rows(values_only=True) if row[0]
        }
        assert details["SCCA ref. no."] == ref
        assert details["Application name"] == record["application_name"], ref
        assert details["Application code"] == record["application_code"], ref
        assert details["Final category"] == record["result"]["final_category"], ref
        assert details["Status"] == "Final", ref

        rating = book["SCC_Rating"]
        assert rating["C1"].value == record["application_name"], ref
        result = book["SCC_Result"]
        shown = result["H24"].value or result["G23"].value
        assert shown == record["result"]["final_category"], ref

        # A3: every interdependency on the record, in order, in its block; its SCCA REF. NO.
        # and FINAL DATE in the details sheet.
        a3 = book["A3 Interdependency"]
        lines = [
            (row[0], row[1], row[2])
            for row in book["SCCA details"].iter_rows(values_only=True)
            if row[0] and row[0].startswith(("Upstream ", "Downstream "))
        ]
        for direction, first in (("upstream", 9), ("downstream", 60)):
            items = [i for i in record["interdependencies"] if i["direction"] == direction]
            for offset, item in enumerate(items):
                cell = a3[f"B{first + offset}"].value
                assert cell and cell.startswith(item["system_name"]), (ref, cell)
                label = f"{direction.capitalize()} {offset + 1}: {item['system_name']}"
                source = item.get("source") or {}
                expected_ref = source.get("ref_no") or "—"
                # The name may carry the application code: "Payment Gateway (DEMO-PAY)".
                match = [line for line in lines if line[0].startswith(label)]
                assert match and match[0][1] == expected_ref, (ref, label, match)
                if source.get("ref_no") and source.get("finalised_at"):
                    assert match[0][2] not in (None, "—"), (ref, label)
            assert a3[f"B{first + len(items)}"].value is None, (ref, direction)


def test_final_scca_pdf_report_matches_the_record(seeded):
    for record in finals(seeded):
        ref = record["ref_no"]
        response = seeded.get(f"/api/scca/assessments/{record['id']}/report.pdf")
        assert response.status_code == 200 and response.data.startswith(b"%PDF"), ref
        reader = PdfReader(io.BytesIO(response.data))
        text = " ".join(" ".join(page.extract_text().split()) for page in reader.pages)
        assert ref in text
        assert " ".join(record["application_name"].split()) in text, ref
        assert record["result"]["final_category"] in text, ref
        assert "SCCA REF. NO." in text and "FINAL DATE" in text
        for item in record["interdependencies"]:
            source = (item.get("source") or {}).get("ref_no")
            if source:
                assert source in text, (ref, source)
        for signoff in record["signoffs"]:
            name = signoff.get("name")
            if name and signoff.get("status") == "approved":
                assert " ".join(name.split()) in text, (ref, name)
        assert f"Page {len(reader.pages)} of {len(reader.pages)}" in text
