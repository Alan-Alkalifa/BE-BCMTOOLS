"""The DR decision (Standard H.03.P.02.01 08.2026, Lampiran 8-10): the decision tree, the
catalogue bands and their edges, the gaps, the configuration tab and its validation, the stored
decision on an SCCA and the reports."""

import io
from types import SimpleNamespace

import pytest
from pypdf import PdfReader

from app.extensions import db
from app.models import SccaAssessment
from app.services.scca import dr
from tests.scca.scca_seed import SAMPLE_RATINGS
from tests.scca.test_scca_api import SAMPLE_ANSWERS, create
from tests.scca.test_scca_config import BASE, as_admin, start_draft
from tests.scca.test_scca_reports import download

MTD = {"Critical": 4, "Very Important": 12, "Important": 24, "Necessary": 48, "Other": None}


def version(dr_config=None):
    standards = [
        SimpleNamespace(
            category=name,
            mtd_from_h=48 if upper is None else None,
            mtd_to_h=upper,
        )
        for name, upper in MTD.items()
    ]
    return SimpleNamespace(recovery_standards=standards, dr_config=dr_config)


def decide(category, alt=None, accepts=None, **kw):
    return dr.decide(version(), category, alt, accepts, **kw)


@pytest.mark.parametrize(
    ("category", "tier"),
    [("Critical", "Gold"), ("Very Important", "Silver (1)")],
)
def test_mandatory_categories_skip_the_questions(category, tier):
    decision = decide(category)
    assert decision["status"] == "complete"
    assert decision["path"] == "mandatory"
    assert decision["outcome"] == dr.PROPOSED
    assert decision["suggested"]["suggested_dr"] == tier
    assert decision["needs"] == []


def test_the_tree_asks_for_the_alternate_process_first():
    decision = decide("Important")
    assert decision["status"] == "needs_answer"
    assert decision["needs"] == ["alt_process"]
    assert decision["outcome"] is None


def test_an_alternate_process_means_no_dr():
    decision = decide("Necessary", alt=True)
    assert decision["outcome"] == dr.NOT_REQUIRED
    assert "over 24 h" in decision["reason"]
    assert decision["suggested"]["suggested_dr"] == "Bronze"  # reference row
    short = decide("Important", alt=True)
    assert short["outcome"] == dr.NOT_REQUIRED
    assert "over" not in short["reason"]


def test_without_an_alternate_process_the_business_must_accept():
    assert decide("Important", alt=False)["needs"] == ["accepts"]
    accepted = decide("Important", alt=False, accepts=True)
    assert accepted["outcome"] == dr.NOT_REQUIRED
    refused = decide("Important", alt=False, accepts=False)
    assert refused["outcome"] == dr.PROPOSED
    assert refused["suggested"]["suggested_dr"] == "Silver (2)"


@pytest.mark.parametrize(("category", "tier"), [("Necessary", "Bronze"), ("Other", "Bronze")])
def test_the_lower_categories_land_in_bronze(category, tier):
    assert decide(category, alt=False, accepts=False)["suggested"]["suggested_dr"] == tier


def test_no_category_runs_nothing():
    decision = decide(None)
    assert decision["status"] == "no_category"
    assert decision["outcome"] is None


@pytest.mark.parametrize(
    ("mtd", "tier"),
    [
        (0, "Platinum"),
        (2, "Platinum"),
        (2.01, "Gold"),
        (4, "Gold"),
        (4.01, "Silver (1)"),
        (12, "Silver (1)"),
        (12.01, "Silver (2)"),
        (24, "Silver (2)"),
        (24.01, "Bronze"),
        (500, "Bronze"),
    ],
)
def test_catalogue_band_edges_are_upper_inclusive(mtd, tier):
    assert dr.catalogue_row(dr.defaults(), mtd)["suggested_dr"] == tier


def test_the_band_edge_is_a_parameter():
    config = dr.defaults()
    config["settings"]["band_upper_inclusive"] = False
    assert dr.catalogue_row(config, 2)["suggested_dr"] == "Gold"
    assert dr.catalogue_row(config, 4)["suggested_dr"] == "Silver (1)"


def test_the_threshold_and_mandatory_categories_are_parameters():
    config = dr.defaults()
    config["settings"]["mandatory_categories"] = ["Critical", "Very Important", "Important"]
    assert decide("Important", config=config)["path"] == "mandatory"
    config = dr.defaults()
    config["settings"]["mtd_threshold_h"] = 12
    assert "over 12 h" in decide("Important", alt=True, config=config)["reason"]


def test_validation_names_the_band_rows():
    config = dr.defaults()
    assert dr.validate_config(config, list(MTD)) == {}
    config["catalogue"][2]["mtd_from_h"] = 3  # overlaps Gold (2 to 4)
    errors = dr.validate_config(config, list(MTD))
    assert "catalogue.2.mtd_from_h" in errors
    config = dr.defaults()
    config["catalogue"][2]["mtd_from_h"] = 5  # leaves a gap after Gold
    assert "Leaves a gap" in dr.validate_config(config, list(MTD))["catalogue.2.mtd_from_h"]
    config = dr.defaults()
    config["catalogue"][0]["mtd_from_h"] = 1
    assert "catalogue.0.mtd_from_h" in dr.validate_config(config, list(MTD))
    config = dr.defaults()
    config["catalogue"][-1]["mtd_to_h"] = 100
    assert "catalogue.4.mtd_to_h" in dr.validate_config(config, list(MTD))
    config = dr.defaults()
    config["settings"]["mtd_threshold_h"] = 0
    del config["characteristics"]["Other"]
    errors = dr.validate_config(config, list(MTD))
    assert "settings.mtd_threshold_h" in errors
    assert "characteristics.Other" in errors


def final_values(rto="1", dr_type="Hot DR"):
    return {"kind": "final", "rto": rto, "dr_type": dr_type}


def test_gap_messages():
    assessment = SimpleNamespace(
        status="draft",
        final_category="Critical",
        formula_version=version(),
        dr_alt_process=None,
        dr_business_accepts=None,
        dr_decision=None,
    )
    assert dr.gap_messages(assessment, "2", "100%") == []
    assert dr.gap_messages(assessment, "2.5", "100%") == [
        "Final RTO 2.5 h is longer than the Gold target of 2 h."
    ]
    both = dr.gap_messages(assessment, "3", "100%")
    assert both == [
        "Final RTO 3 h is longer than 70% of the Critical MTD (2.8 h).",
        "Final RTO 3 h is longer than the Gold target of 2 h.",
    ]
    # The message names its cause: why DR is proposed, and what the Final row says.
    assert dr.gap_messages(assessment, "1", "NA") == [
        "DR is proposed by the DR Decision Tree because DR is mandatory for Critical"
        ' (Lampiran 8), but the Final DR capacity is "NA". Pick a DR capacity on the Final'
        " row, or review the DR answers."
    ]
    assert "Final DR capacity is empty" in dr.gap_messages(assessment, "1", None)[0]
    # No alternate process and the business accepts: DR is not required, so no gap.
    accepted = SimpleNamespace(**{**assessment.__dict__, "final_category": "Important"})
    accepted.dr_alt_process, accepted.dr_business_accepts = False, True
    assert dr.gap_messages(accepted, "1", "NA") == []


def test_a_placeholder_is_not_a_justification_or_a_name():
    assert not dr.meaningful("-")
    assert not dr.meaningful(" n/a ")
    assert not dr.meaningful(None)
    assert dr.meaningful("Ops")
    assert dr.meaningful("Budi S.")
    accepted = SimpleNamespace(
        status="draft",
        final_category="Important",
        formula_version=version(),
        dr_alt_process=False,
        dr_alt_process_note=None,
        dr_business_accepts=True,
        dr_accept_note="-",
        dr_accepted_by="-",
        dr_decision=None,
    )
    assert "justification" in dr.submit_problem(accepted)
    accepted.dr_accept_note = "Branches can queue payments for a day"
    assert "business owner" in dr.submit_problem(accepted)
    accepted.dr_accepted_by = "Desy"
    assert dr.submit_problem(accepted) is None


def test_a_draft_stores_the_decision_and_clears_answers_the_tree_does_not_ask(signed_in):
    draft = create(signed_in, answers=SAMPLE_ANSWERS)
    assert draft["result"]["final_category"] == "Critical"
    assert draft["dr_decision"]["outcome"] == "proposed"
    assert draft["dr_decision"]["suggested"]["suggested_dr"] == "Gold"
    saved = signed_in.put(
        f"/api/scca/assessments/{draft['id']}",
        json={"dr_alt_process": True, "dr_alt_process_note": "Manual"},
    ).json
    # Critical never asks: the stray answer is cleared on save.
    assert saved["dr_alt_process"] is None
    assert saved["dr_alt_process_note"] is None
    stored = db.session.get(SccaAssessment, draft["id"])
    assert stored.dr_decision["suggested"]["suggested_dr"] == "Gold"
    assert stored.dr_decision["characteristics"]["rpo"].startswith("Last successful transaction")


def test_a_lower_category_needs_answers_before_submit(signed_in):
    low = {**SAMPLE_RATINGS, **{code: 1 for code in SAMPLE_RATINGS}}
    answers = [{"code": c, "rating": r, "justification": "x"} for c, r in low.items()]
    draft = create(signed_in, answers=answers)
    assert draft["dr_decision"]["status"] in {"needs_answer", "complete"}
    if draft["dr_decision"]["status"] != "needs_answer":
        pytest.skip("the lowest ratings did not land on a non-mandatory category")
    row = db.session.get(SccaAssessment, draft["id"])
    assert dr.submit_problem(row) == "Answer the DR decision questions on the Recovery tab."
    saved = signed_in.put(
        f"/api/scca/assessments/{draft['id']}",
        json={"dr_alt_process": True, "dr_alt_process_note": "Paper forms"},
    ).json
    assert saved["dr_decision"]["outcome"] == "not_required"
    assert saved["dr_decision"]["reason"]
    assert dr.submit_problem(db.session.get(SccaAssessment, draft["id"])) is None


def test_the_configuration_carries_the_dr_tab(signed_in):
    draft = start_draft(signed_in)
    assert draft["dr"]["settings"]["mtd_threshold_h"] == 24
    assert [row["suggested_dr"] for row in draft["dr"]["catalogue"]] == [
        "Platinum",
        "Gold",
        "Silver (1)",
        "Silver (2)",
        "Bronze",
    ]
    assert set(draft["dr"]["characteristics"]) == set(MTD)


def test_the_dr_tab_is_saved_validated_and_copied(signed_in):
    draft = start_draft(signed_in)
    body = {"catalogue": [dict(row) for row in draft["dr"]["catalogue"]]}
    body["catalogue"][2]["mtd_from_h"] = 3
    refused = signed_in.put(f"{BASE}/{draft['code']}/dr", json=body)
    assert refused.status_code == 422
    assert "catalogue.2.mtd_from_h" in refused.json["details"]
    ok = signed_in.put(
        f"{BASE}/{draft['code']}/dr",
        json={
            "settings": {"mtd_threshold_h": 36, "rto_gap_pct": 60},
            "characteristics": {"Other": {"backup_interval": "On request"}},
        },
    )
    assert ok.status_code == 200, ok.json
    assert ok.json["dr"]["settings"]["mtd_threshold_h"] == 36
    assert ok.json["dr"]["characteristics"]["Other"]["backup_interval"] == "On request"
    assert ok.json["dr"]["characteristics"]["Critical"]["disaster_recovery"] == "Mandatory"
    diff = signed_in.get(f"{BASE}/{draft['code']}/diff").json
    sections = {change["section"] for change in diff["changes"]}
    assert {"DR decision settings", "System characteristics"} <= sections


def test_an_admin_only_edit(client, signed_in):
    draft = start_draft(signed_in)
    from tests.conftest import ALAN, sign_in

    sign_in(client, ALAN, roles=["bcm_user"])
    assert client.put(f"{BASE}/{draft['code']}/dr", json={}).status_code == 403
    as_admin(client)


def test_reports_carry_the_a3_columns_and_the_dr_decision(signed_in):
    from tests.scca.test_scca_reports import create_sample

    assessment_id = create_sample(signed_in)
    pdf = PdfReader(io.BytesIO(download(signed_in, assessment_id, "pdf").data))
    text = " ".join(" ".join(page.extract_text() for page in pdf.pages).split())
    assert "Application Code" in text
    assert "SCCA REF. NO." in text and "FINAL DATE" in text
    assert "DR Decision" in text
    assert "Suggested DR" in text
    assert "Lampiran 8-10" in text

    import openpyxl

    book = openpyxl.load_workbook(io.BytesIO(download(signed_in, assessment_id, "xlsx").data))
    sheet = book["SCCA details"]
    cells = [str(row[0].value or "") for row in sheet.iter_rows(max_col=1)]
    assert any(c.startswith("DR decision") for c in cells)
    assert "DR: alternate business process (Yes/No)" in cells
    assert any(c.startswith("A3 interdependency") for c in cells)
    values = " ".join(str(c.value) for row in sheet.iter_rows() for c in row if c.value)
    assert "Lampiran 8-10" in values


def test_the_upload_reads_the_dr_answers_and_never_the_outcome():
    from app.services.scca.imports import DR_LABELS, _dr_answers

    details = {
        DR_LABELS["dr_alt_process"]: "No",
        DR_LABELS["dr_business_accepts"]: "Yes",
        DR_LABELS["dr_accept_note"]: "Accepted by the board",
        DR_LABELS["dr_accepted_by"]: "Desy",
        "outcome": "No DR required",
    }
    assert _dr_answers(details) == {
        "dr_alt_process": False,
        "dr_business_accepts": True,
        "dr_accept_note": "Accepted by the board",
        "dr_accepted_by": "Desy",
    }
    assert _dr_answers({DR_LABELS["dr_alt_process"]: "maybe"}) == {}


# --- flask scca seed-dr -------------------------------------------------------------------------


def seed_dr(app, *args):
    result = app.test_cli_runner().invoke(args=["scca", "seed-dr", *args])
    assert result.exit_code == 0, result.output
    return result.output


def stored(code=None):
    from sqlalchemy import select

    from app.models import SccaFormulaVersion

    query = select(SccaFormulaVersion).where(SccaFormulaVersion.status != "retired")
    rows = list(db.session.scalars(query.order_by(SccaFormulaVersion.id)))
    return rows if code is None else next(row for row in rows if row.code == code)


def test_seed_dr_fills_a_version_without_a_configuration(app, signed_in):
    row = stored()[0]
    row.dr_config = None
    db.session.commit()

    assert "filled" in seed_dr(app)
    db.session.expire_all()
    saved = stored(row.code).dr_config
    assert saved["catalogue"] == dr.clean(dr.defaults())["catalogue"]
    assert set(saved["characteristics"]) == {
        "Critical",
        "Very Important",
        "Important",
        "Necessary",
        "Other",
    }
    assert [r["suggested_dr"] for r in saved["catalogue"]] == [
        "Platinum",
        "Gold",
        "Silver (1)",
        "Silver (2)",
        "Bronze",
    ]


def test_seed_dr_keeps_what_was_saved_and_repeating_changes_nothing(app, signed_in):
    row = stored()[0]
    custom = dr.clean(dr.defaults())
    custom["settings"]["rto_gap_pct"] = 55
    custom["characteristics"].pop("Other")
    row.dr_config = custom
    db.session.commit()

    assert "filled" in seed_dr(app, "--version", row.code)
    db.session.expire_all()
    saved = stored(row.code).dr_config
    assert saved["settings"]["rto_gap_pct"] == 55
    assert "Other" in saved["characteristics"]

    assert "already complete" in seed_dr(app, "--version", row.code)


def test_seed_dr_reset_replaces_the_saved_configuration(app, signed_in):
    row = stored()[0]
    custom = dr.clean(dr.defaults())
    custom["settings"]["rto_gap_pct"] = 55
    row.dr_config = custom
    db.session.commit()

    assert "reset to the standard" in seed_dr(app, "--version", row.code, "--reset")
    db.session.expire_all()
    assert stored(row.code).dr_config["settings"]["rto_gap_pct"] == 70


def test_seed_dr_names_an_unknown_version(app, signed_in):
    result = app.test_cli_runner().invoke(args=["scca", "seed-dr", "--version", "NOPE"])
    assert result.exit_code != 0
    assert "NOPE" in result.output
