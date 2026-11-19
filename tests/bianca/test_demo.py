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
