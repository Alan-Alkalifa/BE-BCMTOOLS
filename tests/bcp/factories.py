"""Test-only builders: final BIAs written straight through the BIA models (the BIA's own submit
and approval belong to the BIA module and are not exercised here)."""

from datetime import datetime

from app.extensions import db
from app.models import Application, BiancaAssessment, BiancaFunction, BiancaItDependency

GROUP = ("Operations, Technology, Analytics & AI", "Central Operations", "Trade Operations")


def application(code: str, name: str, rto: str | None) -> Application:
    row = db.session.scalar(db.select(Application).where(Application.application_code == code))
    if row is None:
        row = Application(application_code=code, application_name=name, rto_hours=rto)
        db.session.add(row)
        db.session.flush()
    return row


def make_final_bia(
    coordinator,
    *,
    group=GROUP,
    ref_no="BIA-2026-0001",
    finalised_at=datetime(2026, 11, 20, 9, 0),
    functions=(("Kliring", "4 hours", ()),),
    alternate=None,
    status="final",
) -> BiancaAssessment:
    """functions: (name, expected MTD, apps), apps being Applications or ("Others", rto)."""
    bia = BiancaAssessment(
        ref_no=ref_no,
        directorate=group[0],
        sub_directorate=group[1],
        org_group=group[2],
        group_description=f"{group[2]} description",
        status=status,
        finalised_at=finalised_at if status == "final" else None,
        bcm_coordinator_id=coordinator.id,
        bcm_alternate_id=alternate.id if alternate else None,
        created_by_id=coordinator.id,
    )
    for seq, (name, mtd, apps) in enumerate(functions, 1):
        category = (
            "Business Critical"
            if mtd in ("1 hour", "2 hours", "3 hours", "4 hours")
            else ("Important" if mtd in ("8 hours", "1 day") else "Others")
        )
        fn = BiancaFunction(seq=seq, name=name, expected_mtd=mtd, category=category)
        for slot, app in enumerate(apps, 1):
            if isinstance(app, Application):
                dep = BiancaItDependency(
                    seq=slot,
                    application_id=app.id,
                    application_name=app.application_name,
                    rto="6-12 hrs",
                )
            else:
                dep = BiancaItDependency(
                    seq=slot, application_name=app[0], is_other=True, rto=app[1]
                )
            fn.it_dependencies.append(dep)
        bia.functions.append(fn)
    db.session.add(bia)
    db.session.commit()
    return bia
