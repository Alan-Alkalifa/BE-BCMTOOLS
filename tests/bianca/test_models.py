"""BIANCA tables: a BIA with its functions and dependencies saves and reads back."""

from app.extensions import db
from app.models import (
    BiancaApprovalEvent,
    BiancaAssessment,
    BiancaDependency,
    BiancaFunction,
    BiancaItDependency,
    BiancaSignoff,
)


def test_a_bia_saves_with_everything_under_it(app):
    with app.app_context():
        bia = BiancaAssessment(
            directorate="Operations, Technology, Analytics & AI",
            sub_directorate="Information Technology",
            org_group="IT Infrastructure",
            staff_senior=1,
            staff_non_staff=9,
        )
        function = BiancaFunction(
            seq=1,
            name="Payment processing",
            loss=[0, 0, 1_000_000, 5_000_000, 0, 0, 0, 0],
            regulatory_scores=[1, 1, 2, 3, 3, 3, 3, 3],
            customer_scores=[1] * 8,
            suggested_mtd="4 hours",
            expected_mtd="4 hours",
            category="Business Critical",
        )
        function.it_dependencies = [
            BiancaItDependency(seq=1, application_name="AML Solution", rto="2-6 hrs"),
            BiancaItDependency(seq=2, application_name="Typed system", is_other=True),
        ]
        function.dependencies = [BiancaDependency(seq=1, up_name="Team A", up_capacity="70%")]
        bia.functions = [function]
        bia.signoffs = [BiancaSignoff(role="group_head", status="pending")]
        bia.events = [BiancaApprovalEvent(action="submitted", role="bcm_coordinator")]
        db.session.add(bia)
        db.session.commit()

        saved = db.session.get(BiancaAssessment, bia.id)
        assert saved.status == "draft"
        assert saved.input_method == "web"
        assert saved.in_revision is False
        assert saved.functions[0].loss[3] == 5_000_000
        assert [d.seq for d in saved.functions[0].it_dependencies] == [1, 2]
        assert saved.functions[0].it_dependencies[1].is_other is True
        assert saved.functions[0].dependencies[0].up_capacity == "70%"
        assert saved.events[0].action == "submitted"


def test_deleting_a_bia_removes_its_functions(app):
    with app.app_context():
        bia = BiancaAssessment(functions=[BiancaFunction(seq=1, name="X")])
        db.session.add(bia)
        db.session.commit()
        db.session.delete(bia)
        db.session.commit()
        assert db.session.scalars(db.select(BiancaFunction)).all() == []


def test_a_rejected_draft_is_in_revision(app):
    with app.app_context():
        bia = BiancaAssessment(
            status="draft", signoffs=[BiancaSignoff(role="head_of", status="rejected")]
        )
        assert bia.in_revision is True
        bia.status = "in_approval"
        assert bia.in_revision is False
