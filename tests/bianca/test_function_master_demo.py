"""`flask bianca seed-function-master-demo`: BIAs of three periods for a few Groups, so Master
data > Business functions has versions that differ, a lookup, a renamed row and one off the
lookup; `--reset` and `reset-function-master-demo` take them away again."""

from app.extensions import db
from app.models import (
    BiancaAssessment,
    BiancaFunction,
    BiancaFunctionMaster,
    OrganizationUnit,
)
from app.services.bianca import function_master
from app.services.scca.workdays import local_today
from tests.bianca.test_demo import masters
from tests.conftest import ALAN, make_user

UNITS = [
    ("Dir A", "Sub A", "Group A"),
    ("Dir A", "Sub B", "Group B"),
    ("Dir B", "Sub C", "Group C"),
]


def _setup():
    masters()
    db.session.add_all(
        OrganizationUnit(directorate=d, sub_directorate=s, org_group=g) for d, s, g in UNITS
    )
    db.session.commit()
    make_user(
        ALAN,
        roles=("bcm_admin",),
        directorate="Dir A",
        sub_directorate="Sub A",
        org_group="Group A",
    )


def _rows():
    return {
        (row.org_group, row.name): row
        for row in db.session.scalars(db.select(BiancaFunctionMaster))
    }


def test_the_demo_gives_each_function_a_history_a_lookup_a_rename_and_one_off(app):
    _setup()
    runner = app.test_cli_runner()
    result = runner.invoke(
        args=["bianca", "seed-function-master-demo", "--owner", ALAN["email"], "--groups", "3"]
    )
    assert result.exit_code == 0, result.output
    year = local_today().year
    assert db.session.scalar(db.select(db.func.count(BiancaAssessment.id))) == 9

    rows = _rows()
    pay = rows[("Group A", "Payment Settlement")]
    detail = function_master.detail(pay)
    assert [v["period"] for v in detail["report"]] == [str(year - 2), str(year - 1), str(year)]
    assert [v["status"] for v in detail["report"]] == ["final", "final", "draft"]
    second = {(c["part"], c["field"]) for c in detail["report"][1]["changes"]}
    assert ("Part 2a", "Expected MTD") in second
    assert ("Part 4", "Description") in second
    assert any(part == "Part 2a" and field.endswith("· Application") for part, field in second)
    # Group C's draft looked it up from Group A.
    assert detail["used_by"] == 1
    looked = db.session.scalar(
        db.select(BiancaFunction).where(BiancaFunction.lookup_master_id == pay.id)
    )
    assert looked is not None and looked.name == "Payment Settlement"

    renamed = rows[("Group B", "Regulatory Reporting (OJK and BI)")]
    assert [e.kind for e in renamed.events] == ["renamed"]
    off = rows[("Group C", "Vendor Payment Processing")]
    assert off.is_active is False

    again = runner.invoke(
        args=["bianca", "seed-function-master-demo", "--owner", ALAN["email"], "--reset"]
    )
    assert again.exit_code == 0, again.output
    assert "Removed 9 demo BIA(s)." in again.output

    gone = runner.invoke(args=["bianca", "reset-function-master-demo"])
    assert (
        gone.exit_code == 0
        and db.session.scalar(db.select(db.func.count(BiancaFunctionMaster.id))) == 0
    )


def test_a_group_with_a_bia_this_year_keeps_it(app):
    _setup()
    runner = app.test_cli_runner()
    runner.invoke(args=["bianca", "seed-function-master-demo", "--owner", ALAN["email"]])
    result = runner.invoke(args=["bianca", "seed-function-master-demo", "--owner", ALAN["email"]])
    assert result.exit_code == 0, result.output
    assert "skipped (the Group has a BIA this year)" in result.output
