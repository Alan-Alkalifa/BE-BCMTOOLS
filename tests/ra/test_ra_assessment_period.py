"""RA configuration > Assessment period: when New building and Annual review RAs can be started.

The rule (dates that repeat or not, quarters, "open until", "next opens"), the settings (checks,
permissions, audit, the branch following the head office) and every way an RA is started: a new
RA, a new building with its RA, the import, Generate annual review (one and bulk) and changing a
draft's reason. A Structural change and everything done to an RA already started go on."""

from datetime import date

import pytest

from app.extensions import db
from app.models import AuditEvent, Permission, RaAssessment, RaLocation, Role
from app.services.ra import admin_config, assessment_period
from tests.conftest import ALAN, RINA, sign_in
from tests.ra.ra_seed import ADDRESS, seed_ra_formula
from tests.ra.test_ra_api import ASSESSMENTS, create_location, team
from tests.ra.test_ra_branch import create_branch
from tests.ra.test_ra_import import GRIYA, IMPORT, NEW_BUILDING, plan, upload
from tests.ra.test_ra_scope import final_ra, licom_id
from tests.ra.test_ra_signoff import act, assign, complete_assessment, ho_signers
from tests.ra.test_ra_workflow import approve_all

URL = "/api/admin/ra-config/assessment-period"
PAGE_URL = "/api/ra/assessment-period"
MONITORING = "/api/ra/monitoring"


def dates(*periods: tuple[str | None, str | None], repeat: bool = True) -> dict:
    """The Dates setting with these (first day, last day) periods."""
    return {
        "limit": True,
        "mode": "dates",
        "periods": [{"start_date": start, "end_date": end} for start, end in periods],
        "repeat_yearly": repeat,
    }


OCTOBER_TO_DECEMBER = dates(("2026-10-01", "2026-12-31"))
CLOSED = date(2026, 9, 15)
OPEN = date(2026, 10, 15)
CLOSED_MESSAGE = (
    "The assessment period for New building and Annual review is closed. It opens on 1 Oct 2026."
)


@pytest.fixture
def ra(signed_in, monkeypatch):
    from app.services.ra import notifications

    monkeypatch.setattr(notifications.mail, "send", lambda *args, **kw: True)
    seed_ra_formula()
    seed_ra_formula("branch")
    return signed_in


def configure(client, kind="head_office", **body):
    """Save a module's period as the BCM administrator, then go back to Alan (a BCM user)."""
    sign_in(client, ALAN, roles=("bcm_admin",))
    answer = client.put(f"{URL}?kind={kind}", json=body)
    sign_in(client, ALAN)
    return answer


def clock(monkeypatch, day: date) -> None:
    monkeypatch.setattr(assessment_period, "today", lambda: day)


def state(day: str, kind="head_office") -> dict:
    return assessment_period.status(kind, date.fromisoformat(day))


def span(state_: dict) -> tuple:
    return tuple(
        state_[key] and state_[key].isoformat() for key in ("until", "next_opens", "next_until")
    )


# --- the rule ------------------------------------------------------------------------------


def test_without_a_limit_every_reason_can_always_be_started(ra):
    answer = assessment_period.status("head_office", date(2026, 1, 1))
    assert (answer["limited"], answer["open"]) == (False, True)
    assert assessment_period.page_view("head_office")["line"] is None
    assert ra.get(f"{PAGE_URL}?kind=head_office").json["limited"] is False


@pytest.mark.parametrize(
    ("day", "is_open", "until", "next_opens", "next_until"),
    [
        ("2026-09-30", False, None, "2026-10-01", "2026-12-31"),
        # The first and the last day are included.
        ("2026-10-01", True, "2026-12-31", "2027-10-01", "2027-12-31"),
        ("2026-12-31", True, "2026-12-31", "2027-10-01", "2027-12-31"),
        ("2027-01-01", False, None, "2027-10-01", "2027-12-31"),
        # Repeating every year: only the day and month count.
        ("2028-11-15", True, "2028-12-31", "2029-10-01", "2029-12-31"),
    ],
)
def test_dates_that_repeat_every_year(ra, day, is_open, until, next_opens, next_until):
    assert configure(ra, **OCTOBER_TO_DECEMBER).status_code == 200
    answer = state(day)
    assert answer["open"] is is_open
    assert span(answer) == (until, next_opens, next_until)


@pytest.mark.parametrize(
    ("day", "is_open", "until", "next_opens", "next_until"),
    [
        ("2026-11-30", False, None, "2026-12-01", "2027-01-31"),
        ("2026-12-01", True, "2027-01-31", "2027-12-01", "2028-01-31"),
        ("2027-01-15", True, "2027-01-31", "2027-12-01", "2028-01-31"),
        ("2027-01-31", True, "2027-01-31", "2027-12-01", "2028-01-31"),
        ("2027-02-01", False, None, "2027-12-01", "2028-01-31"),
    ],
)
def test_a_period_across_the_new_year(ra, day, is_open, until, next_opens, next_until):
    body = dates(("2026-12-01", "2027-01-31"))
    assert configure(ra, **body).status_code == 200
    answer = state(day)
    assert answer["open"] is is_open
    assert span(answer) == (until, next_opens, next_until)


def test_dates_that_do_not_repeat_count_once(ra):
    assert configure(ra, **{**OCTOBER_TO_DECEMBER, "repeat_yearly": False}).status_code == 200
    assert (state("2026-11-01")["open"], span(state("2026-11-01"))) == (
        True, ("2026-12-31", None, None)
    )  # fmt: skip
    after = state("2027-10-15")
    assert (after["open"], after["next_opens"]) == (False, None)
    assert assessment_period.sentence(after) == "Closed now. It isn't open again yet."
    assert assessment_period.closed_message(after).endswith("It isn't open again yet.")
    before = state("2026-09-01")
    assert before["next_opens"].isoformat() == "2026-10-01"


def test_29_february_is_28_february_in_a_year_without_one(ra):
    body = dates(("2028-02-29", "2028-03-31"))
    assert configure(ra, **body).status_code == 200
    assert span(state("2027-02-28"))[0] == "2027-03-31"
    assert state("2027-02-27")["open"] is False


@pytest.mark.parametrize(
    ("quarters", "day", "is_open", "until", "next_opens"),
    [
        ([4], "2026-09-30", False, None, "2026-10-01"),
        ([4], "2026-10-01", True, "2026-12-31", "2027-10-01"),
        ([2], "2026-06-30", True, "2026-06-30", "2027-04-01"),
        ([2], "2026-07-01", False, None, "2027-04-01"),
        # Quarters that touch are one period.
        ([3, 4], "2026-07-01", True, "2026-12-31", "2027-07-01"),
        ([4, 1], "2026-11-01", True, "2027-03-31", "2027-10-01"),
        ([4, 1], "2027-04-01", False, None, "2027-10-01"),
        # Every quarter is open all the time: no end date.
        ([1, 2, 3, 4], "2026-05-05", True, None, None),
    ],
)
def test_quarters_every_year(ra, quarters, day, is_open, until, next_opens):
    assert configure(ra, limit=True, mode="quarters", quarters=quarters).status_code == 200
    answer = state(day)
    assert answer["open"] is is_open
    assert (answer["until"].isoformat() if answer["until"] else None) == until
    if next_opens:
        assert answer["next_opens"].isoformat() == next_opens


def test_the_preview_says_where_the_period_is_and_lists_the_next_three(ra):
    saved = configure(ra, **OCTOBER_TO_DECEMBER).json
    # The preview follows today's clock, so ask the service for fixed days.
    closed = assessment_period.sentence(state("2026-09-15"))
    assert closed == "Closed now. Opens on 1 Oct 2026 (until 31 Dec 2026)"
    assert assessment_period.sentence(state("2026-11-02")) == "Open now until 31 Dec 2026"
    assert [item["start"] for item in state("2026-09-15")["upcoming"]] == [
        "2026-10-01", "2027-10-01", "2028-10-01",
    ]  # fmt: skip
    assert "text" in saved["preview"] and len(saved["preview"]["upcoming"]) <= 3
    # An open period is the first of the three.
    assert state("2026-11-02")["upcoming"][0] == {"start": "2026-10-01", "end": "2026-12-31"}


# --- the settings ---------------------------------------------------------------------------


def test_the_settings_are_checked_field_by_field(ra):
    sign_in(ra, ALAN, roles=("bcm_admin",))
    start = {"limit": True, "mode": "dates"}
    cases = [
        (
            dates(("2026-12-31", "2026-10-01")),
            {"periods.0.end_date": "The last day can't be before the first day."},
        ),
        (
            dates(("2026-10-01", "2026-12-31"), (None, "2027-03-31")),
            {"periods.1.start_date": "Pick the first day."},
        ),
        (dates(("2026-10-01", None)), {"periods.0.end_date": "Pick the last day."}),
        (dates(), {"periods": "Add at least one period."}),
        (dates(*[("2026-10-01", "2026-10-02")] * 13), {"periods": "At most 12 periods."}),
        # A frontend that knows only one period: the error names its own fields.
        ({**start, "end_date": "2026-12-31"}, {"start_date": "Pick the first day."}),
        (start, {"start_date": "Pick the first day.", "end_date": "Pick the last day."}),
        (
            {"limit": True, "mode": "quarters", "quarters": []},
            {"quarters": "Tick at least one quarter."},
        ),
        (
            {"limit": True, "mode": "quarters", "quarters": [5]},
            {"quarters": "Use quarters 1 to 4."},
        ),
        ({"limit": True, "mode": "weekly"}, {"mode": "Choose Dates or Quarters."}),
    ]  # fmt: skip
    for body, details in cases:
        refused = ra.put(f"{URL}?kind=head_office", json=body)
        assert refused.status_code == 422, body
        assert refused.json["details"] == details
    assert ra.put(f"{URL}?kind=shop", json={}).status_code == 422
    # Nothing is asked while the limit is off; the choice is kept.
    kept = ra.put(
        f"{URL}?kind=head_office", json={"limit": False, "mode": "quarters", "quarters": [2]}
    )
    assert kept.status_code == 200 and kept.json["quarters"] == [2] and kept.json["limit"] is False
    assert ra.get(f"{URL}?kind=head_office").json["preview"]["limited"] is False


def test_who_reads_and_who_changes_the_settings(ra):
    sign_in(ra, RINA, roles=("bcm_user",))
    assert ra.get(f"{URL}?kind=head_office").status_code == 403
    assert ra.put(f"{URL}?kind=head_office", json={}).status_code == 403
    sign_in(ra, ALAN, roles=("bcm_management",))  # ra.config.view
    assert ra.get(f"{URL}?kind=head_office").status_code == 200
    assert ra.put(f"{URL}?kind=head_office", json=OCTOBER_TO_DECEMBER).status_code == 403
    sign_in(ra, ALAN, roles=("bcm_admin",))
    assert ra.put(f"{URL}?kind=head_office", json=OCTOBER_TO_DECEMBER).status_code == 200
    # The write needs its CSRF token.
    forged = ra.put(
        f"{URL}?kind=head_office", json=OCTOBER_TO_DECEMBER, headers={"X-CSRF-Token": "x"}
    )
    assert forged.status_code == 403
    # Nothing was added to Sites configuration.
    assert ra.get("/api/admin/sites-config/assessment-period").status_code == 404


def test_the_pages_read_it_with_their_module_s_access_permission(ra):
    assert configure(ra, **OCTOBER_TO_DECEMBER).status_code == 200
    sign_in(ra, ALAN, roles=("viewer",))  # ra.access and ra_branch.access
    page = ra.get(f"{PAGE_URL}?kind=head_office").json
    assert page["limited"] is True and page["limited_reasons"] == ["new_building", "annual_review"]
    assert ra.get(f"{PAGE_URL}?kind=shop").status_code == 422
    role = Role(code="ra_only", name="ra_only", description="x", permissions=list(
        db.session.scalars(db.select(Permission).where(Permission.code == "ra.access"))
    ))  # fmt: skip
    db.session.add(role)
    db.session.commit()
    sign_in(ra, RINA, roles=("ra_only",))
    assert ra.get(f"{PAGE_URL}?kind=head_office").status_code == 200
    assert ra.get(f"{PAGE_URL}?kind=branch").status_code == 403
    sign_in(ra, RINA, roles=())
    assert ra.get(f"{PAGE_URL}?kind=head_office").status_code == 403


def test_a_change_is_audited_with_the_old_and_new_values(ra):
    configure(ra, **OCTOBER_TO_DECEMBER)
    configure(ra, **OCTOBER_TO_DECEMBER)  # nothing changed: nothing logged
    configure(ra, **dates(("2026-10-01", "2026-11-30")))
    events = db.session.scalars(
        db.select(AuditEvent)
        .filter_by(event="ra.assessment_period_updated")
        .order_by(AuditEvent.id)
    ).all()
    assert len(events) == 2
    assert events[0].detail["kind"] == "head_office"
    assert events[0].detail["changed"]["limit"] == {"from": False, "to": True}
    assert events[1].detail["changed"] == {
        "periods": {
            "from": [{"start_date": "2026-10-01", "end_date": "2026-12-31"}],
            "to": [{"start_date": "2026-10-01", "end_date": "2026-11-30"}],
        }
    }
    sign_in(ra, ALAN, roles=("bcm_admin",))
    shown = ra.get(URL).json
    assert (shown["limit"], shown["periods"]) == (
        True,
        [{"start_date": "2026-10-01", "end_date": "2026-11-30"}],
    )


def test_several_periods_are_each_open_and_touching_ones_are_one(ra):
    body = dates(
        ("2026-03-01", "2026-03-31"),
        ("2026-10-01", "2026-10-31"),
        ("2026-11-01", "2026-11-15"),
    )
    assert configure(ra, **body).status_code == 200
    for day, open_ in (
        (date(2026, 3, 15), True),
        (date(2026, 4, 1), False),
        (date(2026, 11, 10), True),
        (date(2026, 11, 16), False),
        (date(2027, 3, 1), True),  # repeats every year
    ):
        assert assessment_period.status("head_office", day)["open"] is open_, day
    joined = assessment_period.status("head_office", date(2026, 10, 5))
    assert (joined["until"], joined["next_opens"]) == (date(2026, 11, 15), date(2027, 3, 1))


def test_periods_that_happen_once_close_after_the_last_one(ra):
    body = dates(("2026-10-01", "2026-10-31"), ("2027-02-01", "2027-02-28"), repeat=False)
    assert configure(ra, **body).status_code == 200
    between = assessment_period.status("head_office", date(2026, 12, 1))
    assert (between["open"], between["next_opens"]) == (False, date(2027, 2, 1))
    after = assessment_period.status("head_office", date(2027, 3, 1))
    assert (after["open"], after["next_opens"]) == (False, None)


def test_a_period_ending_on_the_last_possible_day_can_be_followed_by_another(ra):
    body = dates(("2026-10-01", "9999-12-31"), ("2027-01-01", "2027-01-31"), repeat=False)
    assert configure(ra, **body).status_code == 200
    assert assessment_period.status("head_office", date(2027, 6, 1))["open"] is True


def test_a_single_period_saved_or_sent_the_old_way_still_works(ra):
    old = {"limit": True, "mode": "dates", "start_date": "2026-10-01", "end_date": "2026-12-31"}
    one = [{"start_date": "2026-10-01", "end_date": "2026-12-31"}]
    # Saved before there could be several periods.
    admin_config.settings().assessment_period = {"head_office": old}
    db.session.commit()
    sign_in(ra, ALAN, roles=("bcm_admin",))
    shown = ra.get(f"{URL}?kind=head_office").json
    assert (shown["periods"], shown["start_date"], shown["end_date"]) == (
        one,
        "2026-10-01",
        "2026-12-31",
    )
    assert assessment_period.status("head_office", date(2026, 11, 1))["open"] is True
    # Sent by a frontend that doesn't know `periods`.
    saved = configure(ra, **{**old, "end_date": "2026-11-30"})
    assert saved.status_code == 200
    assert saved.json["periods"] == [{"start_date": "2026-10-01", "end_date": "2026-11-30"}]


def test_the_branch_follows_the_head_office_or_has_its_own(ra):
    assert configure(ra, **OCTOBER_TO_DECEMBER).status_code == 200
    sign_in(ra, ALAN, roles=("bcm_admin",))
    branch = ra.get(f"{URL}?kind=branch").json
    assert (branch["same_as_head_office"], branch["effective_kind"]) == (True, "head_office")
    assert assessment_period.status("branch", date(2026, 11, 1))["open"] is True
    assert assessment_period.status("branch", date(2026, 5, 1))["open"] is False
    own = configure(
        ra, "branch", limit=True, mode="quarters", quarters=[2], same_as_head_office=False
    )
    assert own.status_code == 200 and own.json["effective_kind"] == "branch"
    assert assessment_period.status("branch", date(2026, 11, 1))["open"] is False
    assert assessment_period.status("branch", date(2026, 5, 1))["open"] is True
    # The head office's own setting is not touched.
    assert assessment_period.status("head_office", date(2026, 11, 1))["open"] is True
    follow = configure(
        ra, "branch", limit=True, mode="quarters", quarters=[2], same_as_head_office=True
    )
    assert follow.json["effective_kind"] == "head_office"


# --- every way an RA is started -----------------------------------------------------------------


def test_a_new_ra_for_a_building_without_one_is_refused_while_closed(ra, monkeypatch):
    building = create_location(ra, name="Griya")
    configure(ra, **OCTOBER_TO_DECEMBER)
    clock(monkeypatch, CLOSED)
    body = {
        "location_id": building["id"],
        "period_year": 2025,
        "assessment_date": "2025-03-10",
        **team(),
    }
    refused = ra.post(ASSESSMENTS, json=body)
    assert refused.status_code == 409 and refused.json["message"] == CLOSED_MESSAGE
    assert db.session.scalar(db.select(db.func.count(RaAssessment.id))) == 0
    clock(monkeypatch, OPEN)
    assert ra.post(ASSESSMENTS, json=body).status_code == 201


def test_a_new_building_with_its_ra_is_refused_while_closed(ra, monkeypatch):
    configure(ra, **OCTOBER_TO_DECEMBER)
    clock(monkeypatch, CLOSED)
    body = {
        "location": {**ADDRESS, "name": "Menara Sentraya"},
        "period_year": 2025,
        "assessment_date": "2025-11-13",
        **team(),
    }
    refused = ra.post(f"{ASSESSMENTS}/new-building", json=body)
    assert refused.status_code == 409 and refused.json["message"] == CLOSED_MESSAGE
    # Nothing was saved: not the building either.
    assert db.session.scalar(db.select(db.func.count(RaLocation.id))) == 0
    clock(monkeypatch, OPEN)
    assert ra.post(f"{ASSESSMENTS}/new-building", json=body).status_code == 201


def test_an_annual_review_is_refused_but_a_structural_change_is_not(ra, monkeypatch):
    building, final = final_ra(ra, name="Griya", due_in=200)
    configure(ra, **OCTOBER_TO_DECEMBER)
    clock(monkeypatch, CLOSED)
    base = {
        "location_id": building["id"],
        "period_year": 2026,
        "assessment_date": "2026-09-15",
        **team(),
    }
    review = ra.post(
        ASSESSMENTS, json={**base, "reason": "annual_review", "copy_from_id": final["id"]}
    )
    assert review.status_code == 409 and review.json["message"] == CLOSED_MESSAGE
    # Left out, the reason is an Annual review for a building with a final RA.
    assert ra.post(ASSESSMENTS, json=base).status_code == 409
    structural = ra.post(
        ASSESSMENTS,
        json={**base, "reason": "structural_change", "due_date": "2026-12-31"},
    )
    assert structural.status_code == 201, structural.json
    assert structural.json["reason"] == "structural_change"


def test_a_draft_cannot_be_turned_into_a_new_building_or_annual_review_while_closed(
    ra, monkeypatch
):
    building, final = final_ra(ra, name="Griya", due_in=200)
    configure(ra, **OCTOBER_TO_DECEMBER)
    clock(monkeypatch, CLOSED)
    draft = ra.post(
        ASSESSMENTS,
        json={
            "location_id": building["id"], "period_year": 2026, "assessment_date": "2026-09-15",
            "reason": "structural_change", "due_date": "2026-12-31", **team(),
        },
    ).json  # fmt: skip
    url = f"{ASSESSMENTS}/{draft['id']}"
    refused = ra.put(url, json={"reason": "annual_review"})
    assert refused.status_code == 409 and refused.json["message"] == CLOSED_MESSAGE
    assert ra.get(url).json["reason"] == "structural_change"
    # The draft is edited as before, and the same reason sent again is no change.
    assert ra.put(url, json={"lic_phone": "0812-9999-0000"}).status_code == 200
    assert (
        ra.put(url, json={"reason": "structural_change", "due_date": "2026-12-30"}).status_code
        == 200
    )
    clock(monkeypatch, OPEN)
    assert ra.put(url, json={"reason": "annual_review"}).status_code == 200


def test_an_ra_already_started_goes_on_after_the_period_closes(ra, monkeypatch):
    configure(ra, **OCTOBER_TO_DECEMBER)
    clock(monkeypatch, OPEN)
    building = create_location(ra, name="Griya")
    draft = complete_assessment(ra, location_id=building["id"])
    assign(ra, draft, ho_signers())
    clock(monkeypatch, date(2027, 1, 20))
    url = f"{ASSESSMENTS}/{draft['id']}"
    assert ra.put(url, json={"lic_phone": "0812-9999-0000"}).status_code == 200
    assert act(ra, draft, "submit").status_code == 200
    approve_all(ra, draft)
    assert db.session.get(RaAssessment, draft["id"]).status == "approved"


def test_generate_annual_review_is_refused_while_closed_one_row_or_many(ra, monkeypatch):
    griya, griya_final = final_ra(ra, name="Griya")
    graha, graha_final = final_ra(ra, name="Graha")
    configure(ra, **OCTOBER_TO_DECEMBER)
    clock(monkeypatch, CLOSED)
    generate = f"{MONITORING}/renewals/generate"
    licom = licom_id()
    one = ra.post(generate, json={"assessment_ids": [griya_final["id"]], "licom_user_id": licom})
    assert one.status_code == 409 and one.json["message"] == CLOSED_MESSAGE
    many = ra.post(
        generate,
        json={"assessment_ids": [griya_final["id"], graha_final["id"]], "licom_user_id": licom},
    )
    assert many.status_code == 409 and many.json["message"] == CLOSED_MESSAGE
    assert db.session.scalar(db.select(db.func.count(RaAssessment.id))) == 2
    clock(monkeypatch, OPEN)
    opened = ra.post(
        generate,
        json={"assessment_ids": [griya_final["id"], graha_final["id"]], "licom_user_id": licom},
    )
    assert opened.status_code == 200 and len(opened.json["created"]) == 2
    assert db.session.scalar(db.select(db.func.count(RaAssessment.id))) == 4


def test_the_import_of_a_new_building_or_an_annual_review_is_refused_while_closed(ra, monkeypatch):
    configure(ra, **OCTOBER_TO_DECEMBER)
    clock(monkeypatch, CLOSED)
    options = {"location": NEW_BUILDING, "assessment": plan()}
    refused = upload(ra, GRIYA.read_bytes(), IMPORT, options=options)
    assert refused.status_code == 409 and refused.json["message"] == CLOSED_MESSAGE
    assert db.session.scalar(db.select(db.func.count(RaLocation.id))) == 0
    explicit = upload(
        ra, GRIYA.read_bytes(), IMPORT,
        options={"location": NEW_BUILDING, "assessment": plan(reason="annual_review")},
    )  # fmt: skip
    assert explicit.status_code == 409
    clock(monkeypatch, OPEN)
    assert upload(ra, GRIYA.read_bytes(), IMPORT, options=options).status_code == 201


def test_an_annual_review_import_for_an_existing_building_is_refused_while_closed(ra, monkeypatch):
    building, final = final_ra(ra, name="Griya", due_in=200)
    configure(ra, **OCTOBER_TO_DECEMBER)
    clock(monkeypatch, CLOSED)
    refused = upload(
        ra,
        GRIYA.read_bytes(),
        IMPORT,
        options={
            "location_id": building["id"],
            "assessment": plan(period_year=2026, assessment_date="2026-09-15"),
        },
    )
    assert refused.status_code == 409 and refused.json["message"] == CLOSED_MESSAGE


def test_a_branch_ra_follows_the_head_office_period_or_its_own(ra, monkeypatch):
    branch = create_branch(ra)
    configure(ra, **OCTOBER_TO_DECEMBER)
    clock(monkeypatch, CLOSED)
    body = {
        "location_id": branch["id"],
        "period_year": 2025,
        "assessment_date": "2025-03-10",
        **team(),
    }
    refused = ra.post(ASSESSMENTS, json=body)
    assert refused.status_code == 409 and refused.json["message"] == CLOSED_MESSAGE
    # Its own setting, open now.
    configure(ra, "branch", limit=True, mode="quarters", quarters=[3], same_as_head_office=False)
    clock(monkeypatch, date(2026, 8, 1))
    assert ra.post(ASSESSMENTS, json=body).status_code == 201


def test_the_page_says_what_to_show(ra, monkeypatch):
    configure(ra, **OCTOBER_TO_DECEMBER)
    clock(monkeypatch, CLOSED)
    closed = ra.get(f"{PAGE_URL}?kind=head_office").json
    assert closed["open"] is False
    assert closed["line"] == (
        "The assessment period is closed. New building and Annual review open on 1 Oct 2026."
    )
    assert closed["reason_note"] == "Opens on 1 Oct 2026" and closed["message"] == CLOSED_MESSAGE
    clock(monkeypatch, OPEN)
    opened = ra.get(f"{PAGE_URL}?kind=head_office").json
    assert opened["line"] == "The assessment period is open until 31 Dec 2026."
    assert opened["reason_note"] is None and opened["message"] is None


def test_the_preview_of_what_is_typed_saves_nothing(ra, monkeypatch):
    clock(monkeypatch, CLOSED)
    sign_in(ra, ALAN, roles=("bcm_management",))  # ra.config.view is enough to preview
    url = f"{URL}/preview?kind=head_office"
    shown = ra.post(url, json=OCTOBER_TO_DECEMBER).json
    assert shown["text"] == "Closed now. Opens on 1 Oct 2026 (until 31 Dec 2026)"
    assert (shown["open"], shown["next_opens"]) == (False, "2026-10-01")
    clock(monkeypatch, OPEN)
    assert ra.post(url, json=OCTOBER_TO_DECEMBER).json["text"] == "Open now until 31 Dec 2026"
    off = ra.post(url, json={"limit": False}).json
    assert (off["limited"], off["text"]) == (False, "No limit: RAs can be started at any time.")
    # The same checks as a save, and nothing was saved.
    bad = ra.post(url, json=dates(("2026-10-01", "2026-09-01")))
    assert bad.status_code == 422 and "periods.0.end_date" in bad.json["details"]
    assert ra.get(f"{URL}?kind=head_office").json["limit"] is False
    # A branch that follows the head office previews the head office's period.
    configure(ra, **OCTOBER_TO_DECEMBER)
    sign_in(ra, ALAN, roles=("bcm_management",))
    follows = ra.post(
        f"{URL}/preview?kind=branch", json={"limit": True, "same_as_head_office": True}
    )
    assert follows.json["text"] == "Open now until 31 Dec 2026"
    sign_in(ra, RINA, roles=("bcm_user",))
    assert ra.post(url, json=OCTOBER_TO_DECEMBER).status_code == 403
