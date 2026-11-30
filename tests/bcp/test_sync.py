"""BCP > Manage: when a BCP is behind its Group's BIA (a newer final BIA, or an RTO changed in the
application master), the preview of the differences and the sync itself (D26, D64-D66)."""

from datetime import datetime
from unittest.mock import ANY

import pytest

from app.extensions import db
from app.models import Application, BcpFunction, BiancaFunction
from app.services.bcp import completeness, copy, plans, sync
from app.services.bcp import config as bcp_config
from tests.bcp.factories import application, make_final_bia
from tests.conftest import ALAN, RINA, make_user


@pytest.fixture
def user(app):
    bcp_config.seed()
    db.session.commit()
    return make_user(ALAN, roles=("bcm_user",))


@pytest.fixture
def plan(user):
    murex = application("MRX", "Murex", "2-6 hrs")
    bia = make_final_bia(
        user,
        functions=(
            ("Kliring", "4 hours", (murex,)),
            ("Laporan", "1 day", ()),
            ("Setelmen", "2 hours", ()),
        ),
    )
    return plans.create(bia.id, user)


def murex() -> Application:
    return db.session.scalar(db.select(Application).where(Application.application_code == "MRX"))


# --- Detection -----------------------------------------------------------------------------------


def test_up_to_date_plan_needs_no_sync(plan):
    assert sync.status(plan) is None


def test_newer_final_bia_with_critical_needs_sync(plan, user):
    make_final_bia(user, ref_no="BIA-2026-0002", finalised_at=datetime(2026, 11, 25))
    result = sync.status(plan)
    assert result["reasons"] == ["newer_bia"]
    assert result["bia"]["ref_no"] == "BIA-2026-0002"


def test_newer_bia_without_critical_is_not_a_sync(plan, user):
    make_final_bia(
        user,
        ref_no="BIA-2026-0002",
        finalised_at=datetime(2026, 11, 25),
        functions=(("Kliring", "1 week", ()),),
    )
    assert sync.status(plan) is None
    assert plans.no_longer_required(plan) is not None


def test_rto_changed_in_master(plan):
    murex().rto_hours = "4-8 hrs"
    db.session.flush()
    assert sync.status(plan) == {"reasons": ["rto_changed"], "bia": ANY, "apps": 1}
    assert sync.status(plan)["bia"]["ref_no"] == "BIA-2026-0001"


def test_blank_or_missing_master_rto_is_ignored(plan):
    app = murex()
    app.rto_hours = ""
    db.session.flush()
    assert sync.rto_drift(plan) == 0
    db.session.delete(app)
    db.session.flush()
    assert sync.rto_drift(plan) == 0


def test_only_draft_and_in_approval_are_checked(plan, user):
    make_final_bia(user, ref_no="BIA-2026-0002", finalised_at=datetime(2026, 11, 25))
    plan.status = "in_approval"
    assert sync.status(plan)["reasons"] == ["newer_bia"]
    plan.status = "invalid"
    assert sync.status(plan) is None


# --- Matching ------------------------------------------------------------------------------------


def _bcp(seq, name):
    return BcpFunction(seq=seq, name=name, category="Business Critical", in_bia=True)


def _bia(seq, name, category="Business Critical", mtd=None):
    return BiancaFunction(seq=seq, name=name, category=category, expected_mtd=mtd)


def test_seq_fallback_only_pairs_a_pure_rename():
    # Laporan (seq 2) left the BIA and Rekonsiliasi (another category) took seq 2: not a rename.
    current = [_bcp(1, "Kliring"), _bcp(2, "Laporan")]
    current[1].category = "Important"
    incoming = [_bia(1, "Kliring"), _bia(2, "Rekonsiliasi")]
    pairs, added, removed = copy.match_functions(current, incoming)
    assert [(a.name, b.name) for a, b in pairs] == [("Kliring", "Kliring")]
    assert [f.name for f in added] == ["Rekonsiliasi"]
    assert [f.name for f in removed] == ["Laporan"]


def test_function_back_in_the_bia_gets_its_row_back():
    gone = _bcp(2, "Laporan")
    gone.in_bia = False
    current = [_bcp(1, "Kliring"), gone]
    incoming = [_bia(1, "Kliring"), _bia(2, "Laporan")]
    pairs, added, removed = copy.match_functions(current, incoming)
    assert [(a.name, b.name) for a, b in pairs] == [("Kliring", "Kliring"), ("Laporan", "Laporan")]
    assert added == [] and removed == []


def test_duplicate_names_match_one_to_one():
    current = [_bcp(1, "Kliring"), _bcp(2, "Kliring")]
    incoming = [_bia(1, "Kliring"), _bia(3, "Kliring")]
    pairs, added, removed = copy.match_functions(current, incoming)
    assert [(a.seq, b.seq) for a, b in pairs] == [(1, 1), (2, 3)]
    assert added == [] and removed == []


def test_name_then_seq_matching():
    current = [_bcp(1, "Kliring"), _bcp(2, "Laporan")]
    incoming = [_bia(1, " kliring "), _bia(2, "Laporan harian"), _bia(3, "Setelmen")]
    pairs, added, removed = copy.match_functions(current, incoming)
    assert [(a.name, b.name) for a, b in pairs] == [
        ("Kliring", " kliring "),
        ("Laporan", "Laporan harian"),
    ]
    assert [f.name for f in added] == ["Setelmen"] and removed == []


# --- Preview and sync ----------------------------------------------------------------------------


@pytest.fixture
def renewal(plan, user):
    """Kliring goes to 2 hours, Setelmen drops to 1 day (not critical), Laporan is gone and
    Rekonsiliasi is new."""
    return make_final_bia(
        user,
        ref_no="BIA-2026-0002",
        finalised_at=datetime(2026, 11, 25),
        functions=(
            ("Kliring", "2 hours", (murex(),)),
            ("Setelmen", "1 day", ()),
            ("Rekonsiliasi", "4 hours", ()),
        ),
    )


def _named(plan, name):
    return next(fn for fn in plan.functions if fn.name == name)


def test_preview_lists_changes_and_changes_nothing(plan, user, renewal):
    before = plan.revision
    result = sync.preview(plan, user)
    assert result["reasons"] == ["newer_bia"]
    assert result["to_bia"]["ref_no"] == "BIA-2026-0002"
    assert [f["name"] for f in result["functions"]["added"]] == ["Rekonsiliasi"]
    assert [f["name"] for f in result["functions"]["removed"]] == ["Laporan"]
    changed = result["functions"]["changed"]
    kliring = {"name": "Kliring", "field": "expected_mtd", "before": "4 hours", "after": "2 hours"}
    assert kliring in changed
    setelmen = {
        "name": "Setelmen",
        "field": "category",
        "before": "Business Critical",
        "after": "Important",
    }
    assert setelmen in changed
    assert result["coordinator"] is None and result["you_keep_editing"] is True
    assert plan.revision == before and len(plan.functions) == 3


def test_sync_keeps_ids_fields_and_rows(plan, user, renewal):
    kliring = _named(plan, "Kliring")
    kliring.fields = {"k2_system_network": {"core_banking": "SIBS"}}
    kliring_id = kliring.id
    rows_before = len(plan.workarounds)
    synced = sync.run(plan, plan.revision, renewal.id, user)
    kliring = db.session.get(BcpFunction, kliring_id)
    assert kliring.expected_mtd == "2 hours"
    assert kliring.fields["k2_system_network"]["core_banking"] == "SIBS"
    assert {f.name: f.in_bia for f in synced.functions} == {
        "Kliring": True,
        "Laporan": False,
        "Setelmen": True,
        "Rekonsiliasi": True,
    }
    assert synced.bia_ref_no == "BIA-2026-0002" and synced.bia_assessment_id == renewal.id
    assert len(synced.workarounds) == rows_before
    assert synced.events[-1].action == "synced"
    assert synced.events[-1].detail["added"] == 1 and synced.events[-1].detail["removed"] == 1
    assert sync.status(synced) is None


def test_demoted_function_leaves_procedure_rows(plan, user, renewal):
    setelmen = _named(plan, "Setelmen")
    row = plan.workarounds[0]
    row.functions = [setelmen.id]
    preview = sync.preview(plan, user)
    assert preview["rows_affected"][0]["dropped"] == ["Setelmen"]
    assert preview["rows_affected"][0]["becomes_all"] is True
    sync.run(plan, plan.revision, renewal.id, user)
    assert row.functions == "all"


def test_completeness_ignores_functions_not_in_bia(plan, user, renewal):
    synced = sync.run(plan, plan.revision, renewal.id, user)
    payload = bcp_config.load(synced.config_version_id).payload
    missing = completeness.missing(synced, payload)["k2_system_network"]
    assert not any("Laporan" in item for item in missing)
    assert any("Rekonsiliasi" in item for item in missing)


def test_coordinator_change_moves_edit_rights(plan, user):
    rina = make_user(RINA, roles=("bcm_user",))
    newer = make_final_bia(rina, ref_no="BIA-2026-0002", finalised_at=datetime(2026, 11, 25))
    assert sync.preview(plan, user)["you_keep_editing"] is False
    synced = sync.run(plan, plan.revision, newer.id, user)
    assert synced.coordinator_id == rina.id
    assert plans.can_edit(synced, user) is False


def test_rto_only_sync_updates_apps_only(plan, user):
    murex().rto_hours = "4-8 hrs"
    db.session.flush()
    preview = sync.preview(plan, user)
    assert preview["reasons"] == ["rto_changed"]
    rto = {"name": "Kliring", "field": "rto", "before": "Murex: 2-6 hrs", "after": "Murex: 4-8 hrs"}
    assert rto in preview["functions"]["changed"]
    synced = sync.run(plan, plan.revision, plan.bia_assessment_id, user)
    assert _named(synced, "Kliring").apps[0]["rto"] == "4-8 hrs"
    assert synced.bia_ref_no == "BIA-2026-0001"
    assert sync.status(synced) is None


def test_rto_of_a_function_not_in_the_bia_is_not_a_sync(plan, user):
    # Kliring (with Murex) leaves the BIA; later the Murex RTO changes in the master.
    newer = make_final_bia(
        user,
        ref_no="BIA-2026-0002",
        finalised_at=datetime(2026, 11, 25),
        functions=(("Setelmen", "2 hours", ()), ("Rekonsiliasi", "4 hours", ())),
    )
    synced = sync.run(plan, plan.revision, newer.id, user)
    assert _named(synced, "Kliring").in_bia is False
    murex().rto_hours = "4-8 hrs"
    db.session.flush()
    assert sync.status(synced) is None


# --- Review findings of Rencana 4 (minor) ---------------------------------------------------------


def test_duplicate_names_prefer_the_same_seq():
    current = [_bcp(1, "Kliring"), _bcp(3, "Kliring")]
    incoming = [_bia(3, "Kliring"), _bia(4, "Kliring")]
    pairs, added, removed = copy.match_functions(current, incoming)
    assert [(a.seq, b.seq) for a, b in pairs] == [(3, 3), (1, 4)]


def test_preview_says_whether_you_can_still_open_the_bcp(plan, user):
    rina = make_user(RINA, roles=("bcm_user",))
    plan.alternate_id = rina.id
    db.session.commit()
    make_final_bia(user, ref_no="BIA-2026-0002", finalised_at=datetime(2026, 11, 25))
    mine = sync.preview(plan, user)
    assert mine["you_keep_editing"] is True and mine["you_keep_access"] is True
    theirs = sync.preview(plan, rina)
    assert theirs["you_keep_editing"] is False and theirs["you_keep_access"] is False


def test_rto_only_sync_without_the_bia_row(plan, user):
    from app.models import BiancaAssessment

    db.session.delete(db.session.get(BiancaAssessment, plan.bia_assessment_id))
    plan.bia_assessment_id = None
    db.session.commit()
    murex().rto_hours = "4-8 hrs"
    db.session.flush()
    found = sync.status(plan)
    assert found["reasons"] == ["rto_changed"] and found["bia"]["id"] is None
    synced = sync.run(plan, plan.revision, None, user)
    assert _named(synced, "Kliring").apps[0]["rto"] == "4-8 hrs"


def test_preview_lists_signers_that_would_no_longer_qualify(plan, user):
    rina = make_user(RINA, roles=("bcm_user",))
    plan.signoff_users = {"head_of": rina.id}
    db.session.commit()
    make_final_bia(
        user, ref_no="BIA-2026-0002", finalised_at=datetime(2026, 11, 25), alternate=rina
    )
    assert sync.preview(plan, user)["signers_blocked"] == ["Approval by: Head of terkait"]
