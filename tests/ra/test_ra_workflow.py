"""RA Monitoring (overview, renewals, register, bottlenecks) and the Approval lists."""

import io
from datetime import date, datetime, timedelta

import openpyxl
import pytest

from app.extensions import db
from app.models import RaAssessment, RaSignoff, User
from app.services.ra import monitoring
from app.services.scca.workdays import local_today
from tests.conftest import ALAN, RINA, sign_in
from tests.ra.ra_seed import seed_ra_formula
from tests.ra.test_ra_api import ASSESSMENTS, create, create_location
from tests.ra.test_ra_signoff import (
    BUDI,
    DEWI,
    HO_ROLES,
    act,
    as_user,
    assign,
    complete_assessment,
    ho_signers,
)

MONITORING = "/api/ra/monitoring"
APPROVALS = "/api/ra/approvals"


@pytest.fixture
def ra(signed_in):
    seed_ra_formula()
    seed_ra_formula("branch")
    return signed_in


def watching(client):
    """Alan as BCM management too (ra.monitor): Monitoring shows every RA of the side."""
    sign_in(client, ALAN, roles=("bcm_user", "bcm_management"))
    return client


def approve_all(client, assessment):
    for person in (ALAN, RINA, BUDI, DEWI):
        assert act(as_user(client, person), assessment, "approve").status_code == 200
    as_user(client, ALAN)


def set_due(assessment_id: int, due: date) -> None:
    db.session.get(RaAssessment, assessment_id).due_date = due
    db.session.commit()


@pytest.fixture
def portfolio(ra):
    """Griya: approved (due in 20 days) with a draft renewal; Graha: in sign-off at its first
    step; Menara: a draft only; Sentraya: nothing yet."""
    griya = create_location(ra, name="Griya")
    approved = complete_assessment(ra, location_id=griya["id"])
    assign(ra, approved, ho_signers())
    act(ra, approved, "submit")
    approve_all(ra, approved)
    set_due(approved["id"], local_today() + timedelta(days=20))
    renewal = create(ra, location_id=griya["id"], period_year=2026, assessment_date="2026-03-01")

    graha = create_location(ra, name="Graha")
    pending = complete_assessment(ra, location_id=graha["id"])
    assign(ra, pending, ho_signers())
    act(ra, pending, "submit")

    menara = create_location(ra, name="Menara")
    draft = create(ra, location_id=menara["id"])
    create_location(ra, name="Sentraya")
    return {"approved": approved, "renewal": renewal, "pending": pending, "draft": draft}


def test_overview(ra, portfolio):
    data = watching(ra).get(f"{MONITORING}/overview").json
    assert data["cards"] == {
        "locations": 4,
        "assessed": 1,
        "not_assessed": 3,
        "drafts": 2,
        "need_revision": 0,
        "in_revision": 0,
        "returned": 0,
        "in_signoff": 1,
        "overdue_renewals": 0,
        "due_in_90_days": 1,
        "high_residual": data["cards"]["high_residual"],
        "stuck_approvals": 0,
        "waiting_submission": 2,
        "escalated": 0,
        "overdue": 0,
        "due_30": 1,
        "due_90": 0,
        "due_31_60": 0,
        "due_61_90": 0,
    }
    assert sum(row["locations"] for row in data["by_level"]) == 1
    assert len(data["approved_per_month"]) == 12
    assert data["approved_per_month"][-1]["assessments"] == 1
    # Branches are their own module.
    assert ra.get(f"{MONITORING}/overview?kind=branch").json["cards"]["locations"] == 0


def test_org_values_loads_assessments_in_one_query(ra, portfolio):
    """The RAs of every location come in one query, not one per location (N+1)."""
    from sqlalchemy import event

    statements = []

    def record(conn, cursor, statement, *args):
        statements.append(statement)

    engine = db.engine
    event.listen(engine, "before_cursor_execute", record)
    try:
        response = watching(ra).get(f"{MONITORING}/org-values")
    finally:
        event.remove(engine, "before_cursor_execute", record)
    assert response.status_code == 200
    reads = [
        s for s in statements if s.lstrip().upper().startswith("SELECT ra_assessments.".upper())
    ]
    assert len(reads) == 1


def test_renewals(ra, portfolio):
    data = ra.get(f"{MONITORING}/renewals").json
    assert data["counts"] == {
        "overdue": 0, "due_30": 1, "due_90": 0, "due_31_60": 0, "due_61_90": 0,
    }  # fmt: skip
    row = data["items"][0]
    assert row["location"]["name"] == "Griya"
    assert row["approved"]["id"] == portfolio["approved"]["id"]
    assert row["open"]["id"] == portfolio["renewal"]["id"]
    assert (row["bucket"], row["renewal_band"], row["days_left"]) == ("due_30", "due_30", 20)

    set_due(portfolio["approved"]["id"], local_today() - timedelta(days=3))
    overdue = ra.get(f"{MONITORING}/renewals").json
    assert overdue["counts"]["overdue"] == 1
    assert ra.get(f"{MONITORING}/overview").json["cards"]["overdue_renewals"] == 1


def test_renewal_cards_split_31_to_90_days_in_two_as_bias(ra, portfolio):
    """Due in 60 days is 31–60 days, Due in 90 days 61–90; due_90 stays 31–90 days."""
    approved = portfolio["approved"]["id"]
    for days, band in ((45, "due_31_60"), (75, "due_61_90")):
        set_due(approved, local_today() + timedelta(days=days))
        data = ra.get(f"{MONITORING}/renewals").json
        other = "due_61_90" if band == "due_31_60" else "due_31_60"
        assert (data["counts"]["due_90"], data["counts"][band], data["counts"][other]) == (1, 1, 0)
        assert data["items"][0]["renewal_band"] == band
        assert ra.get(f"{MONITORING}/renewals?bucket={band}").json["total"] == 1
        assert ra.get(f"{MONITORING}/renewals?bucket={other}").json["total"] == 0
        assert ra.get(f"{MONITORING}/renewals?bucket=due_90").json["total"] == 1
        cards = ra.get(f"{MONITORING}/overview").json["cards"]
        assert (cards["due_90"], cards[band], cards[other]) == (1, 1, 0)
    for days, band in (
        (-1, "overdue"),
        (0, "due_30"),
        (30, "due_30"),
        (31, "due_31_60"),
        (60, "due_31_60"),
        (61, "due_61_90"),
        (90, "due_61_90"),
        (91, "later"),
    ):
        assert monitoring.renewal_band(days) == band, days


def test_register_and_filters(ra, portfolio):
    rows = watching(ra).get(f"{MONITORING}/register").json
    assert rows["total"] == 4
    assert [row["location"]["name"] for row in rows["items"]] == [
        "Graha",
        "Griya",
        "Menara",
        "Sentraya",
    ]
    states = {
        "approved": ["Griya"],
        "draft": ["Griya", "Menara"],
        "in_signoff": ["Graha"],
        "none": ["Graha", "Menara", "Sentraya"],
    }
    for state, names in states.items():
        found = ra.get(f"{MONITORING}/register?state={state}").json["items"]
        assert [row["location"]["name"] for row in found] == names, state
    assert ra.get(f"{MONITORING}/register?q=gri").json["total"] == 1
    # The Assessor column: who made the RA shown (as SCCA's), not its LIC.
    assessors = {row["location"]["name"]: row["assessor"] for row in rows["items"]}
    assert assessors == {"Graha": ALAN["name"], "Griya": ALAN["name"], "Menara": ALAN["name"],
                         "Sentraya": None}  # fmt: skip
    # The RAs popover lists each building's RAs, newest first (like SCCA's register).
    for row in rows["items"]:
        assert len(row["history"]) == row["assessment_count"]
        assert all(
            {"id", "ref_no", "status", "is_returned"} <= set(item) for item in row["history"]
        )
    paged = ra.get(f"{MONITORING}/register?per_page=3&page=2").json
    assert (paged["total"], paged["pages"], len(paged["items"])) == (4, 2, 1)


def test_register_period_keeps_a_location_by_either_ra(ra, portfolio):
    """Griya's approved RA is dated 2025 and its renewal draft 2026: it shows in both years.
    Sentraya has no RA and stays listed."""

    def names(query):
        found = watching(ra).get(f"{MONITORING}/register?{query}").json["items"]
        return [row["location"]["name"] for row in found]

    in_2025 = names("date_from=2025-01-01&date_to=2025-12-31")
    in_2026 = names("date_from=2026-01-01&date_to=2026-12-31")
    assert "Griya" in in_2025 and "Griya" in in_2026
    assert "Sentraya" in in_2025 and "Sentraya" in in_2026
    # Graha and Menara only have RAs dated 2025.
    assert "Graha" in in_2025 and "Graha" not in in_2026
    assert "Menara" not in in_2026
    assert names("date_from=2030-01-01") == ["Sentraya"]


def test_bottlenecks_inbox_upcoming_and_board(ra, portfolio):
    rows = ra.get(f"{MONITORING}/bottlenecks").json["items"]
    assert [row["id"] for row in rows] == [portfolio["pending"]["id"]]
    assert rows[0]["step"] == "prepared_by"
    assert rows[0]["signer"]["name"] == ALAN["name"]
    assert rows[0]["working_days_waiting"] >= 0

    # Alan signs the first step; Rina the next one.
    assert [row["id"] for row in ra.get(f"{APPROVALS}/inbox").json["items"]] == [
        portfolio["pending"]["id"]
    ]
    rina = as_user(ra, RINA)
    assert rina.get(f"{APPROVALS}/inbox").json["total"] == 0
    assert [row["id"] for row in rina.get(f"{APPROVALS}/upcoming").json["items"]] == [
        portfolio["pending"]["id"]
    ]
    # The board is for ra.manage.
    assert rina.get(f"{APPROVALS}/board").status_code == 403
    sign_in(ra, RINA, roles=("bcm_admin",))
    board = ra.get(f"{APPROVALS}/board?step=prepared_by").json
    assert board["total"] == 1
    assert ra.get(f"{APPROVALS}/board?step=reviewed_by").json["total"] == 0


def test_board_filters_bulk_reminder_and_exports(ra, portfolio):
    pending = portfolio["pending"]
    sign_in(ra, RINA, roles=("bcm_admin",))
    assert ra.get(f"{APPROVALS}/board?wait=ok").json["total"] == 1
    assert ra.get(f"{APPROVALS}/board?wait=escalated").json["total"] == 0
    assert ra.get(f"{APPROVALS}/board?level=none").json["total"] in (0, 1)
    assert ra.get(f"{APPROVALS}/board?approver_id=999999").json["total"] == 0

    # Excel of the board with its filters in words, and the other two tabs.
    board = ra.get(f"{APPROVALS}/board.xlsx?step=prepared_by")
    assert board.status_code == 200
    sheet = openpyxl.load_workbook(io.BytesIO(board.data)).active
    assert sheet["A2"].value.startswith("Filters: Step ")
    assert sheet.cell(6, 1).value == pending["ref_no"]
    assert ra.get(f"{APPROVALS}/inbox.xlsx").status_code == 200
    assert ra.get(f"{APPROVALS}/history.xlsx").status_code == 200
    assert ra.get(f"{APPROVALS}/other.xlsx").status_code == 404
    assert ra.get(f"{ASSESSMENTS}/export.xlsx").status_code == 200

    # Bulk reminder: sent once, then skipped (already reminded today); a stranger id is skipped.
    ids = [pending["id"], 999999]
    first = ra.post(f"{APPROVALS}/nudge", json={"assessment_ids": ids}).json
    assert [row["id"] for row in first["sent"] + first["failed"]] == [pending["id"]]
    again = ra.post(f"{APPROVALS}/nudge", json={"assessment_ids": ids}).json
    assert {row["id"] for row in again["skipped"]} == set(ids) or first["failed"]
    assert ra.post(f"{APPROVALS}/nudge", json={"assessment_ids": []}).status_code == 422


def test_history(ra, portfolio):
    history = ra.get(f"{APPROVALS}/history").json["items"]
    # Alan submitted both and approved the first step of the approved one.
    actions = [(row["action"], row["assessment"]["id"]) for row in history]
    assert ("approved", portfolio["approved"]["id"]) in actions
    assert ("submitted", portfolio["pending"]["id"]) in actions
    only = ra.get(f"{APPROVALS}/history?action=approved").json["items"]
    assert {row["action"] for row in only} == {"approved"}


def test_coming_up_names_my_step_and_how_many_steps_sign_before_it(ra, portfolio):
    """As SCCA's Coming up: the user's later step and how far away it is, nearest first."""
    pending = portfolio["pending"]["id"]
    for person, steps in ((RINA, 1), (BUDI, 2), (DEWI, 3)):
        row = as_user(ra, person).get(f"{APPROVALS}/upcoming").json["items"][0]
        assert (row["id"], row["steps_before_mine"]) == (pending, steps)
        assert row["my_step"] == HO_ROLES[steps]
        assert row["my_step_title"] and row["my_step_short"]
        # Still the step it waits for now.
        assert row["step"] == "prepared_by"
    # The inbox doesn't carry them.
    assert "my_step" not in as_user(ra, ALAN).get(f"{APPROVALS}/inbox").json["items"][0]


def test_my_history_filters_and_words_as_sccas(ra, portfolio):
    """Decision, step, highest residual, reason and the day filter My history; each row says
    the decision in SCCA's words, who acted when it wasn't me and the note."""
    approved, pending = portfolio["approved"], portfolio["pending"]
    assert act(ra, pending, "return", comment="Fix H05.").status_code == 200

    def items(query=""):
        return ra.get(f"{APPROVALS}/history?{query}").json["items"]

    rejected = items("decision=rejected")
    assert [(row["assessment"]["id"], row["decision"]) for row in rejected] == [
        (pending["id"], "Rejected")
    ]
    assert (rejected[0]["note"], rejected[0]["by"], rejected[0]["kind"]) == (
        "Fix H05.", None, "rejected",
    )  # fmt: skip
    assert {row["kind"] for row in items("decision=approved")} == {"approved"}
    assert {row["assessment"]["id"] for row in items("decision=submitted")} == {
        approved["id"],
        pending["id"],
    }
    assert {row["role"] for row in items("step=prepared_by")} == {"prepared_by"}
    reason = rejected[0]["assessment"]["reason"]
    assert items(f"reason={reason}")
    other = next(value for value in ("annual_review", "structural_change") if value != reason)
    assert items(f"reason={other}") == []
    assert items("level=none") == [
        row for row in items() if row["assessment"]["highest_residual_level"] is None
    ]
    today = local_today().isoformat()
    assert len(items(f"from={today}&to={today}")) == len(items())
    assert items("to=2000-01-01") == []
    # An unknown decision is ignored, and the older action filter still works.
    assert len(items("decision=nonsense")) == len(items())
    assert {row["action"] for row in items("action=returned")} == {"returned"}
    # The Excel follows the filters.
    response = ra.get(f"{APPROVALS}/history.xlsx?decision=rejected")
    sheet = openpyxl.load_workbook(io.BytesIO(response.data)).active
    header = [cell.value for cell in sheet[5]]
    rows = [[cell.value for cell in row] for row in sheet.iter_rows(min_row=6)]
    assert [row[header.index("Decision")] for row in rows] == ["Rejected"]


def test_history_names_approvals_on_my_behalf_and_steps_taken_from_me():
    """The user's view of an event: BCM approving for them, or giving their step to someone
    else, reads Approved on my behalf / Reassigned away from me, with who did it. A return at a
    step is Rejected; BCM's return of a final RA (no step waiting) is Reopened."""
    from types import SimpleNamespace

    from app.services.ra import monitoring

    me, bcm = SimpleNamespace(id=1), SimpleNamespace(id=2, display_name="Bea BCM")

    def event(action, actor, for_user=None, role="checked_by"):
        return SimpleNamespace(
            action=action, role=role, user_id=actor.id, user=actor,
            for_user_id=for_user.id if for_user else None,
        )  # fmt: skip

    cases = [
        (event("approved", me), "approved", None),
        (event("approved", bcm, for_user=me), "approved_on_behalf", "Bea BCM"),
        (event("approved", me, for_user=bcm), "approved", None),
        (event("returned", me), "rejected", None),
        (event("returned", bcm, role=None), "reopened", "Bea BCM"),
        (event("reassigned", bcm, for_user=me), "reassigned", "Bea BCM"),
        (event("reassigned", me, for_user=bcm), "signer_changed", None),
        (event("submitted", me), "submitted", None),
    ]
    for item, kind, by in cases:
        assert (monitoring.history_kind(item, me), monitoring.history_by(item, me)) == (kind, by)


def test_board_reason_filter(ra, portfolio):
    sign_in(ra, RINA, roles=("bcm_admin",))
    row = ra.get(f"{APPROVALS}/board").json["items"][0]
    assert ra.get(f"{APPROVALS}/board?reason={row['reason']}").json["total"] == 1
    other = next(
        value for value in ("annual_review", "structural_change") if value != row["reason"]
    )
    assert ra.get(f"{APPROVALS}/board?reason={other}").json["total"] == 0
    response = ra.get(f"{APPROVALS}/board.xlsx?reason={other}")
    sheet = openpyxl.load_workbook(io.BytesIO(response.data)).active
    assert "Reason " in sheet["A2"].value


def test_approval_exports_follow_the_tables_sort(ra, portfolio):
    """As SCCA's: the Excel lists the rows in the order the table shows them."""

    def buildings(direction):
        response = ra.get(f"{APPROVALS}/history.xlsx?sort=assessment&dir={direction}")
        sheet = openpyxl.load_workbook(io.BytesIO(response.data)).active
        column = [cell.value for cell in sheet[5]].index("Building")
        return [row[column].value for row in sheet.iter_rows(min_row=6)]

    ascending = buildings("asc")
    assert ascending == sorted(ascending)
    assert buildings("desc") == sorted(ascending, reverse=True)
    assert set(ascending) == {"Griya", "Graha"}


def test_waiting_submission_and_escalated_states(ra, portfolio):
    def names(state):
        rows = watching(ra).get(f"{MONITORING}/register?state={state}").json["items"]
        return sorted(row["location"]["name"] for row in rows)

    assert names("waiting_submission") == ["Griya", "Menara"]
    assert names("escalated") == []
    pending = db.session.get(RaAssessment, portfolio["pending"]["id"])
    pending.submitted_at -= timedelta(days=21)
    db.session.commit()
    assert names("escalated") == ["Graha"]
    assert names("in_signoff") == ["Graha"]
    assert watching(ra).get(f"{MONITORING}/overview").json["cards"]["escalated"] == 1


def test_manage_lists_drafts_and_mine(ra, portfolio):
    drafts = ra.get(f"{ASSESSMENTS}?status=draft").json
    assert drafts["total"] == 2
    # Manage, as SCCA's: Alan's drafts, with his role and what to do next.
    mine = ra.get(f"{ASSESSMENTS}?status=draft&mine=1").json["items"]
    assert {row["my_role"] for row in mine} == {"assessor"}
    assert all(row["next_step"] for row in mine)
    rina = as_user(ra, RINA)
    assert rina.get(f"{ASSESSMENTS}?status=draft&mine=1").json["total"] == 0
    # Outside Manage she sees only the drafts she signs (she isn't BCM).
    signs = set(
        db.session.scalars(
            db.select(RaSignoff.assessment_id)
            .join(RaAssessment, RaAssessment.id == RaSignoff.assessment_id)
            .join(User, User.id == RaSignoff.signer_id)
            .where(RaAssessment.status == "draft", User.username == RINA["email"])
        )
    )
    listed = rina.get(f"{ASSESSMENTS}?status=draft").json["items"]
    assert {row["id"] for row in listed} == signs


def test_escalation_level_and_assessment_period(ra, portfolio):
    # Graha has waited three weeks at its first step: past the escalation threshold (7 days).
    pending = db.session.get(RaAssessment, portfolio["pending"]["id"])
    pending.submitted_at -= timedelta(days=21)
    db.session.commit()
    row = ra.get(f"{MONITORING}/bottlenecks").json["items"][0]
    assert (row["level"], row["reminders_sent"], row["escalated_at"]) == ("escalated", 0, None)
    assert ra.get(f"{MONITORING}/overview").json["cards"]["stuck_approvals"] == 1
    # The inbox still lists it: the period filter only applies when one is given.
    assert ra.get(f"{APPROVALS}/inbox").json["total"] == 1

    # Graha's RA is dated 10 March 2025.
    in_2025 = ra.get(f"{MONITORING}/bottlenecks?from=2025-01-01&to=2025-12-31").json
    assert in_2025["total"] == 1
    assert ra.get(f"{MONITORING}/bottlenecks?date_from=2026-01-01").json["total"] == 0
    assert ra.get(f"{MONITORING}/overview?from=2026-01-01").json["cards"]["stuck_approvals"] == 0


def test_step_averages(ra, portfolio):
    items = ra.get(f"{MONITORING}/bottlenecks/step-averages").json["items"]
    # Griya's RA went through the four head office steps.
    assert [item["step"] for item in items] == [
        "prepared_by",
        "acknowledged_by_unit",
        "reviewed_by",
        "acknowledged_by_bcm",
    ]
    assert all(item["approvals"] == 1 for item in items)
    assert all(item["average_working_days"] is not None for item in items)
    branch = ra.get(f"{MONITORING}/bottlenecks/step-averages?kind=branch").json["items"]
    assert [item["approvals"] for item in branch] == [0, 0, 0]


def test_a_name_that_starts_like_a_formula_is_exported_as_text(ra):
    """OWASP formula injection: a building named like a formula (typed or imported) is a text
    cell in the Monitoring export, never a formula Excel would run."""
    name = '=HYPERLINK("http://evil.example","Klik")'
    create_location(ra, name=name)
    response = watching(ra).get(f"{MONITORING}/register.xlsx?state=none")
    sheet = openpyxl.load_workbook(io.BytesIO(response.data)).active
    cell = next(row[1] for row in sheet.iter_rows(min_row=6) if row[1].value == name)
    assert cell.data_type == "s"


def test_excel_exports(ra, portfolio):
    response = watching(ra).get(f"{MONITORING}/register.xlsx?state=none")
    assert response.status_code == 200
    assert response.mimetype.endswith("spreadsheetml.sheet")
    assert "ra_register_head_office_all_all.xlsx" in response.headers["Content-Disposition"]
    sheet = openpyxl.load_workbook(io.BytesIO(response.data)).active
    assert sheet["A1"].value == "RA HO List"
    assert sheet["A2"].value == "Filters: Status none"
    headers = [cell.value for cell in sheet[5]]
    assert headers == [
        "Building ID", "Building", "Region", "Directorate", "Sub Directorate", "Group",
        "Division", "Department", "RA", "Period", "Reason", "Assessment date", "Status",
        "Waiting for", "Highest residual", "Final on", "Renewal date", "Assessor", "LICOM",
    ]  # fmt: skip
    assert "RAs" not in headers
    assert [sheet.cell(row, 2).value for row in range(6, sheet.max_row + 1)] == [
        "Graha",
        "Menara",
        "Sentraya",
    ]
    assert all(sheet.cell(row, 1).value.startswith("HO-") for row in range(6, sheet.max_row + 1))
    # Statuses in SCCA's words; a building without an RA is one row with the RA left empty.
    assert [sheet.cell(row, 13).value for row in range(6, 9)] == ["In approval", "Draft", None]
    assert sheet.cell(6, 4).value == "OPS"  # the Directorate column

    # The ticked buildings only, with every RA of each: Griya's final RA and its renewal draft.
    griya = portfolio["approved"]["location"]["id"]
    picked = ra.get(f"{MONITORING}/register.xlsx?ids={griya}")
    sheet = openpyxl.load_workbook(io.BytesIO(picked.data)).active
    assert sheet["A2"].value == "Filters: 1 selected"
    rows = [[cell.value for cell in row] for row in sheet.iter_rows(min_row=6)]
    assert [(row[1], row[8], row[12]) for row in rows] == [
        ("Griya", portfolio["renewal"]["ref_no"], "Draft"),
        ("Griya", portfolio["approved"]["ref_no"], "Final"),
    ]
    # Dates are Excel dates, not text.
    final = rows[1]
    assert isinstance(final[11], datetime) and isinstance(final[15], datetime)
    assert isinstance(final[16], datetime)
    assert sheet.cell(7, 12).number_format == "d mmm yyyy"
    stuck = openpyxl.load_workbook(io.BytesIO(ra.get(f"{MONITORING}/bottlenecks.xlsx").data))
    assert stuck.active["A6"].value == portfolio["pending"]["ref_no"]
    renewals = ra.get(f"{MONITORING}/renewals.xlsx")
    assert openpyxl.load_workbook(io.BytesIO(renewals.data)).active["B6"].value == "Griya"
    assert ra.get(f"{MONITORING}/crises.xlsx").status_code == 400


@pytest.mark.parametrize(
    "path",
    [
        f"{MONITORING}/overview",
        f"{MONITORING}/bottlenecks/step-averages",
        f"{MONITORING}/register.xlsx",
        f"{MONITORING}/renewals",
        f"{MONITORING}/register",
        f"{MONITORING}/bottlenecks",
        f"{MONITORING}/regions",
        f"{APPROVALS}/inbox",
        f"{APPROVALS}/upcoming",
        f"{APPROVALS}/history",
        f"{APPROVALS}/board",
    ],
)
def test_requires_sign_in(client, path):
    assert client.get(path).status_code == 401


def test_revision_lists_the_rs_returned_for_changes_as_sccas(ra, portfolio):
    """A draft a signer returned is Need revision until its assessor accepts the return, then
    In revision: each its own state, card and words (SCCA's Revisi, in two steps)."""
    assert act(ra, portfolio["pending"], "return", comment="Fix H05.").status_code == 200

    def states():
        cards = watching(ra).get(f"{MONITORING}/overview").json["cards"]
        names = {
            state: [
                row["location"]["name"]
                for row in ra.get(f"{MONITORING}/register?state={state}").json["items"]
            ]
            for state in (
                "need_revision",
                "in_revision",
                "returned",
                "draft",
                "waiting_submission",
                "in_signoff",
            )  # fmt: skip
        }
        return cards, names

    def exported(state):
        response = ra.get(f"{MONITORING}/register.xlsx?state={state}")
        sheet = openpyxl.load_workbook(io.BytesIO(response.data)).active
        status = [cell.value for cell in sheet[5]].index("Status") + 1
        return [(sheet.cell(row, 2).value, sheet.cell(row, status).value)
                for row in range(6, sheet.max_row + 1)]  # fmt: skip

    cards, names = states()
    assert (cards["drafts"], cards["need_revision"], cards["in_revision"]) == (2, 1, 0)
    assert (cards["returned"], cards["in_signoff"], cards["waiting_submission"]) == (1, 0, 2)
    # Draft is every draft (SCCA's "Draft: All"); Waiting for submission those never returned.
    assert names == {
        "need_revision": ["Graha"], "in_revision": [], "returned": ["Graha"],
        "draft": ["Graha", "Griya", "Menara"], "waiting_submission": ["Griya", "Menara"],
        "in_signoff": [],
    }  # fmt: skip
    graha = ra.get(f"{MONITORING}/register?state=need_revision").json["items"][0]
    assert (graha["open"]["is_returned"], graha["open"]["revision_state"]) == (
        True,
        "need_revision",
    )
    assert exported("need_revision") == [("Graha", "Need revision")]

    # The assessor saves a change: In revision, as SCCA's.
    url = f"/api/ra/assessments/{portfolio['pending']['id']}"
    assert as_user(ra, ALAN).put(url, json={"lic_phone": "0812-7777-8888"}).status_code == 200
    cards, names = states()
    assert (cards["need_revision"], cards["in_revision"], cards["returned"]) == (0, 1, 1)
    assert (names["need_revision"], names["in_revision"]) == ([], ["Graha"])
    assert exported("in_revision") == [("Graha", "In revision")]
