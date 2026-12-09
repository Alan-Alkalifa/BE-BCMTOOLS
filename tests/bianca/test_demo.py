from app.extensions import db
from app.models import Application, BiancaAssessment, RaLocation
from app.services.bianca import completeness
from app.services.bianca import demo_manage as demo
from tests.conftest import ALAN, make_user

GROUP = {"directorate": "Dir A", "sub_directorate": "Sub A", "org_group": "Group A"}


def masters():
    db.session.add_all(
        [
            Application(application_code="OMNI", application_name="Omni", rto_hours="6", rpo="LDB"),
            Application(
                application_code="CORE", application_name="Core", rto_hours="2-4 hrs", rpo="LST"
            ),
            Application(
                application_code="CRM", application_name="CRM", rto_hours="12 hrs", rpo="LSB"
            ),
            RaLocation(name="Graha", code="HO-1", kind="head_office"),
            RaLocation(name="Menara", code="HO-2", kind="head_office"),
        ]
    )
    db.session.commit()


def test_ten_demo_bias_are_made_and_the_complete_ones_can_be_submitted(app):
    masters()
    owner = make_user(ALAN, **GROUP)
    made = demo.seed(owner, 10)
    db.session.commit()
    assert len(made) == 10
    assert len({bia.ref_no for bia in made}) == 10
    statuses = [bia.status for bia in made]
    assert statuses.count("draft") == 8 and statuses.count("in_approval") == 2
    assert {bia.input_method for bia in made} == {"web", "excel"}
    complete, incomplete = made[:5], made[5:8]
    assert all(completeness.problems(bia) == [] for bia in complete)
    assert all(completeness.problems(bia) for bia in incomplete)
    assert all(bia.directorate == "Dir A" and 1 <= len(bia.functions) <= 4 for bia in made)


def test_reset_removes_only_the_demo_ones_and_seed_is_repeatable(app):
    masters()
    owner = make_user(ALAN, **GROUP)
    from app.schemas.bianca.assessment import AssessmentIn
    from app.services.bianca import assessments

    real = assessments.create(AssessmentIn.model_validate({"group_description": "Real"}), owner)
    demo.seed(owner, 4)
    db.session.commit()
    assert demo.reset(owner) == 4
    db.session.commit()
    remaining = db.session.scalars(db.select(BiancaAssessment)).all()
    assert [b.id for b in remaining] == [real.id]
    assert len(demo.seed(owner, 2)) == 2


def test_seed_needs_applications_and_locations(app):
    import pytest

    from app.errors import ValidationFailed

    owner = make_user(ALAN, **GROUP)
    with pytest.raises(ValidationFailed):
        demo.seed(owner, 1)


def test_the_cli_command(app):
    masters()
    make_user(ALAN, **GROUP)
    runner = app.test_cli_runner()
    result = runner.invoke(args=["bianca", "seed-demo", "--owner", ALAN["email"], "--count", "10"])
    assert result.exit_code == 0, result.output
    assert "10 demo BIAs created" in result.output
    again = runner.invoke(args=["bianca", "seed-demo", "--owner", ALAN["email"], "--reset"])
    assert "10 earlier demo BIAs deleted" in again.output
    missing = runner.invoke(
        args=["bianca", "seed-demo", "--owner", "nobody@example.com", "--count", "1"]
    )
    assert missing.exit_code != 0 and "No user" in missing.output


def test_demo_bias_stay_marked_when_the_group_has_a_master_description(app):
    """The Group's description in Master data is every BIA's, but not the demo ones': their
    mark is how --reset finds them again."""
    from app.services.bianca import organization

    masters()
    owner = make_user(ALAN, **GROUP)  # the Group is in the structure with its person
    organization.ensure_units(tuple(GROUP.values()))[-1].description = "From Master data"
    db.session.commit()
    made = demo.seed(owner, 3)
    assert all(bia.group_description.startswith(demo.DEMO_MARK) for bia in made)
    assert demo.reset(owner) == 3


def test_what_the_mom_of_23_november_leaves_optional(app):
    """IT systems and upstreams / downstreams are optional (one that is added is filled in); the
    resources at the alternate site aren't asked of a function working from home; the financial
    loss formula is a note, not required."""
    masters()
    owner = make_user(ALAN, **GROUP)
    bia = next(b for b in demo.seed(owner, 10) if completeness.problems(b) == [])
    fn = bia.functions[0]
    fn.it_dependencies.clear()
    fn.dependencies.clear()
    bia.loss_formula = None
    db.session.flush()
    assert completeness.problems(bia) == []

    fn.alt_site_strategy = "Work from Home/ Place with Internet/ Office Network Connection"
    fn.res_pc = fn.res_phone = fn.res_fax = fn.res_copier = None
    assert completeness.problems(bia) == []
    fn.alt_site_strategy = "Dedicated BCP Site"
    assert any("PC is required" in problem for problem in completeness.problems(bia))


def test_others_rows_each_need_who_and_how_many(app):
    """Others in rows (added with + on the form): each row names who they are and how many; a note
    typed as plain text (the workbook's) is only required."""
    masters()
    owner = make_user(ALAN, **GROUP)
    bia = next(b for b in demo.seed(owner, 10) if completeness.problems(b) == [])
    bia.personnel_counts = {**(bia.personnel_counts or {}), "staff_others": 8}
    bia.personnel_notes = {"staff_others": "Contract staff (5); Outsourced (3)"}
    assert completeness.problems(bia) == []
    bia.personnel_notes = {"staff_others": " (5); Outsourced ()"}
    found = completeness.problems(bia)
    assert any("Others 1: say who they are." in p for p in found)
    assert any("Others 2: say how many." in p for p in found)
    bia.personnel_notes = {"staff_others": "Contractors from the vendor"}
    assert completeness.problems(bia) == []
    assert completeness.other_rows("A (1); B (2)") == [("A", 1), ("B", 2)]
    assert completeness.other_rows("plain text") is None


def test_a_function_has_no_more_staff_than_the_group(app):
    """Part 3's total staff of a function is at most the Group's personnel (RA questionnaire);
    a function working from home isn't asked its BCP seats."""
    masters()
    owner = make_user(ALAN, **GROUP)
    bia = next(b for b in demo.seed(owner, 10) if completeness.problems(b) == [])
    personnel = sum(int(n or 0) for n in bia.personnel_counts.values())
    fn = bia.functions[0]
    fn.total_staff = personnel
    assert completeness.problems(bia) == []
    fn.total_staff = personnel + 1
    assert any("more than the Group's" in p for p in completeness.problems(bia))
    fn.total_staff = personnel
    fn.alt_site_strategy = "Work from Home/ Place with Internet/ Office Network Connection"
    fn.seats_current = fn.seats_required = None
    assert completeness.problems(bia) == []
