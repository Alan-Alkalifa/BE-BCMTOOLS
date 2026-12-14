"""One BIA a Group a period, the period set by the assessment windows (period.py, MoM 14 Dec):
a BIA started in a window belongs to that run of it, one started under a window exception to
the latest run that had started, and one of a reason open all year to the calendar year."""

from datetime import datetime, timedelta

from app.extensions import db
from app.models import BiancaAssessment, BiancaFunctionVersion
from app.services.bianca import assessments, config, period
from tests.bianca.test_approval import GROUP
from tests.bianca.test_bianca_windows import TODAY, _add_window, _mark_windowed, _shift, win_client
from tests.conftest import ALAN, RINA, sign_in

__all__ = ["win_client"]  # the fixture
BASE = "/api/bianca/assessments"
ORG = (GROUP["directorate"], GROUP["sub_directorate"], GROUP["org_group"])


def _yearly(version, name="BIA Window"):
    """Both reasons in a window that runs every year around TODAY."""
    _mark_windowed(version, "new_group", "annual_review")
    window = _add_window(
        version,
        ["new_group", "annual_review"],
        TODAY - timedelta(days=14),
        TODAY + timedelta(days=30),
        name=name,
    )
    window.repeat_yearly = True
    db.session.commit()
    return window


def test_a_bia_belongs_to_the_window_run_it_was_started_in(win_client, monkeypatch):
    version = config.active_version()
    _yearly(version)
    sign_in(win_client, ALAN)
    label = (
        f"BIA Window {TODAY.year} ({(TODAY - timedelta(days=14)).strftime('%d %b %Y')}"
        f" - {(TODAY + timedelta(days=30)).strftime('%d %b %Y')})"
    )
    # The form says which period a BIA started today would have.
    shown = win_client.get("/api/bianca/org-period", query_string=GROUP).json
    assert shown["period"] == label and shown["taken"] is None
    assert shown["period_detail"]["window"] == f"BIA Window {TODAY.year}"

    first = win_client.post(BASE, json={"functions": [{"name": "Payments"}]})
    assert first.status_code == 201, first.json
    bia = db.session.get(BiancaAssessment, first.json["id"])
    assert period.label(bia) == label
    # The master business function records the run as the version's period.
    version_row = db.session.scalar(db.select(BiancaFunctionVersion))
    assert version_row.period == label

    # A second in the same run: refused, naming the run.
    again = win_client.post(BASE, json={})
    assert again.status_code == 422
    assert again.json["details"]["org_group"] == (
        f"{GROUP['org_group']} already has a BIA for {label}: {first.json['ref_no']} (a draft)."
        " Continue that draft, or delete it to start a new one."
    )
    taken = win_client.get("/api/bianca/org-period", query_string=GROUP).json
    assert taken["taken"]["ref_no"] == first.json["ref_no"]

    # Next year's run is another period, whatever the first one is.
    _shift(monkeypatch, 366)
    nxt = win_client.post(BASE, json={})
    assert nxt.status_code == 201, nxt.json
    assert period.label(db.session.get(BiancaAssessment, nxt.json["id"])).startswith(
        f"BIA Window {TODAY.year + 1} ("
    )


def test_a_window_exception_catches_up_with_the_latest_run(win_client, monkeypatch):
    version = config.active_version()
    _yearly(version)
    sign_in(win_client, ALAN)
    first = win_client.post(BASE, json={}).json

    # After the run closed, BCM grants an exception: it is still that run's period.
    _shift(monkeypatch, 45)
    today = TODAY + timedelta(days=45)
    sign_in(win_client, RINA, roles=("administrator",))
    granted = win_client.post(
        "/api/bianca/window-exceptions",
        json={
            "reason": "annual_review",
            **GROUP,
            "ends_on": (today + timedelta(days=10)).isoformat(),
            "note": "Late review",
        },
    )
    assert granted.status_code == 201, granted.json
    sign_in(win_client, ALAN)
    shown = win_client.get("/api/bianca/org-period", query_string=GROUP).json
    assert shown["period"].startswith(f"BIA Window {TODAY.year} (")
    assert shown["taken"]["ref_no"] == first["ref_no"]
    refused = win_client.post(BASE, json={})
    assert refused.status_code == 422 and "BIA Window" in refused.json["details"]["org_group"]

    # Without the first, the exception's BIA is made, in that run's period.
    assessments.delete(db.session.get(BiancaAssessment, first["id"]))  # closed: BCM's call
    db.session.commit()
    sign_in(win_client, RINA, roles=("administrator",))
    win_client.post(  # with no BIA left, the Group's next one is an Initial assessment
        "/api/bianca/window-exceptions",
        json={
            "reason": "new_group",
            **GROUP,
            "ends_on": (today + timedelta(days=10)).isoformat(),
            "note": "Late start",
        },
    )
    sign_in(win_client, ALAN)
    made = win_client.post(BASE, json={})
    assert made.status_code == 201, made.json
    bia = db.session.get(BiancaAssessment, made.json["id"])
    bia.created_at = datetime.combine(today, datetime.min.time())
    db.session.commit()
    assert period.label(bia).startswith(f"BIA Window {TODAY.year} (")


def test_closed_windows_and_reasons_open_all_year(win_client):
    version = config.active_version()
    _mark_windowed(version, "new_group")
    sign_in(win_client, ALAN)
    # No window open: no period to show (starting is refused by the window).
    shown = win_client.get("/api/bianca/org-period", query_string=GROUP).json
    assert shown["period"] is None and shown["taken"] is None

    # Open all year: the calendar year, as before the windows.
    _mark_windowed(version)
    version.payload = {**version.payload, "window_reasons": {"new_group": "all_year"}}
    db.session.commit()
    assert period.upcoming(ORG, TODAY) == period.year(TODAY)
    assert win_client.get("/api/bianca/org-period", query_string=GROUP).json["period"] == str(
        TODAY.year
    )


def test_a_bia_from_before_the_windows_counts_against_a_run_of_its_year(win_client):
    version = config.active_version()
    sign_in(win_client, ALAN)
    old = win_client.post(BASE, json={}).json  # open all year: the calendar year
    row = db.session.get(BiancaAssessment, old["id"])
    row.created_at = datetime.combine(TODAY, datetime.min.time())
    db.session.commit()
    assert period.label(row) == str(TODAY.year)

    _yearly(version)
    refused = win_client.post(BASE, json={})
    assert refused.status_code == 422
    assert old["ref_no"] in refused.json["details"]["org_group"]
