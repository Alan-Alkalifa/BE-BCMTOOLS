"""Mock data for trying the whole flow by hand, from BIA to BCP
(`flask bcp seed-walkthrough --owner EMAIL`, decided 8 Dec 2026). Never in production.

A new database has no office buildings or applications, so a BIA can't pick its locations and
applications and the BCP made from it shows them empty. This command fills those gaps once and
leaves two starting points, both coordinated by OWNER:

1. Office buildings: the five DUMMY head offices of `flask ra seed-buildings`, when there is no
   approved building yet.
2. Applications: a few WALK-* applications, when there is no active application yet.
3. A signer: the demo signer of `bcp seed-demo`, when OWNER is the only active user (a
   coordinator can't sign the review and approval steps).
4. A complete draft BIA of OWNER's own Group (the profile's; skipped when it has none), made
   through the BIA service like the web form, with the BIA module's demo content
   (`bianca/demo_manage`) on the WALK-* applications (they have the RPO a submit needs). Its first
   function is business critical and OWNER is its BCM Coordinator, so once final its BCP is
   OWNER's to create: Submit it, take it through BIA approval, then create its BCP.
5. A final BIA of the Group WALK_GROUP with locations and applications from the masters: it is
   under "Waiting to start" in BCP > Manage at once, for trying the BCP without the BIA approval.

`reset(owner)` removes 4 and 5 and the BCPs made from them; the masters stay for other demos.
"""

from __future__ import annotations

from datetime import timedelta

from ...extensions import db
from ...models import (
    Application,
    BcpPlan,
    BiancaAssessment,
    BiancaFunction,
    BiancaItDependency,
    User,
)
from ...schemas.bianca.assessment import AssessmentIn
from ..admin import rbac
from ..bianca import assessments, attachments, demo_manage, lookups
from ..scca.workdays import now_utc
from . import config
from .demo import DIRECTORATE, SUB_DIRECTORATE, _category, _ensure_signer

WALK_PREFIX = "BIA-WALK-"
WALK_GROUP = "Settlement Operations (Walkthrough)"
# The draft BIA's group description: the BIA demo mark, so it reads as demo data everywhere.
WALK_DRAFT_MARK = f"{demo_manage.DEMO_MARK}Walkthrough: "
# code, name, category, RTO hours, RPO: made up, like the other demo masters. A BIA takes an
# application's RTO and RPO from here, and can't be submitted without them.
APPLICATIONS = (
    ("WALK-CORE", "Core Banking (walkthrough)", "Critical", "2", "LDB"),
    ("WALK-SWIFT", "SWIFT Gateway (walkthrough)", "Critical", "4", "LDB"),
    ("WALK-RECON", "Reconciliation System (walkthrough)", "Very Important", "8", "LST"),
    ("WALK-GL", "General Ledger (walkthrough)", "Important", "24", "LST"),
)
# name, expected MTD, application codes.
FUNCTIONS = (
    ("Settlement transaksi harian", "2 hours", ("WALK-CORE", "WALK-SWIFT")),
    ("Rekonsiliasi nostro", "4 hours", ("WALK-RECON",)),
    ("Laporan settlement bulanan", "1 day", ("WALK-GL",)),
)


class WalkthroughError(Exception):
    """Why the mock data can't be made, in words for the operator."""


def _buildings() -> tuple[list, str | None]:
    places = list(lookups.locations(limit=200))
    if places:
        return places, None
    from ..ra import sample_buildings

    made = sample_buildings.seed()
    return list(lookups.locations(limit=200)), f"{len(made)} DUMMY office buildings made"


def _applications() -> tuple[dict[str, Application], str | None]:
    rows = {
        row.application_code: row
        for row in db.session.scalars(
            db.select(Application).where(Application.application_code.startswith("WALK-"))
        )
    }
    added = 0
    for code, name, category, rto, rpo in APPLICATIONS:
        if code in rows:
            rows[code].is_active = True
            rows[code].rpo = rows[code].rpo or rpo
            continue
        rows[code] = Application(
            application_code=code,
            application_name=name,
            category=category,
            rto_hours=rto,
            rpo=rpo,
            description=f"{name}: demo data for the BIA to BCP walkthrough.",
            directorate=DIRECTORATE,
            is_active=True,
        )
        db.session.add(rows[code])
        added += 1
    db.session.flush()
    return rows, (f"{added} WALK-* applications made" if added else None)


def walkthrough_bias() -> list[BiancaAssessment]:
    return list(
        db.session.scalars(
            db.select(BiancaAssessment).where(BiancaAssessment.ref_no.startswith(WALK_PREFIX))
        )
    )


def draft_bias(owner: User) -> list[BiancaAssessment]:
    """OWNER's walkthrough draft BIAs, whatever state they reached since."""
    return list(
        db.session.scalars(
            db.select(BiancaAssessment).where(
                BiancaAssessment.created_by_id == owner.id,
                BiancaAssessment.group_description.startswith(WALK_DRAFT_MARK),
            )
        )
    )


def reset(owner: User) -> int:
    """Remove OWNER's walkthrough BIAs and the BCPs made from them. Returns how many BIAs went."""
    bias = walkthrough_bias() + draft_bias(owner)
    ids = [bia.id for bia in bias]
    if ids:
        for plan in db.session.scalars(
            db.select(BcpPlan).where(BcpPlan.bia_assessment_id.in_(ids))
        ):
            db.session.delete(plan)
        db.session.flush()
    for bia in bias:
        db.session.delete(bia)
    db.session.commit()
    return len(bias)


def _draft_bia(owner: User, places: list, apps: dict[str, Application]) -> BiancaAssessment:
    """A complete draft of OWNER's Group, as the web form saves it, ready to Submit."""
    data = demo_manage.content(0, places, list(apps.values()))
    data["group_description"] = f"{WALK_DRAFT_MARK}settlement dan rekonsiliasi harian."
    # The coordinator picked on the form is the one who may create the Group's BCP.
    data["bcm_coordinator_id"] = owner.id
    # A BCP is made only for a BIA with a business critical function (MTD of 4 hours or less).
    data["functions"][0]["expected_mtd"] = "4 hours"
    signers, owner_signs = demo_manage._signers(owner)
    if signers:
        data["signoff_users"] = signers
    bia = assessments.create(
        AssessmentIn.model_validate(data), owner, enforce_signer_sod=not owner_signs
    )
    # The mark finds the draft again for --reset: keep it over the master description.
    bia.group_description = data["group_description"]
    # Submit needs the Group's organisation structure: a placeholder file.
    attachments.store_org_structure(
        bia, owner, "demo-organisation-structure.pdf", demo_manage.DEMO_ORG_PDF
    )
    return bia


def _final_bia(owner: User, places: list, apps: dict[str, Application]) -> BiancaAssessment:
    main, alt = places[0], places[1] if len(places) > 1 else places[0]
    number = len(walkthrough_bias()) + 1
    bia = BiancaAssessment(
        ref_no=f"{WALK_PREFIX}{number:04d}",
        directorate=DIRECTORATE,
        sub_directorate=SUB_DIRECTORATE,
        org_group=WALK_GROUP,
        group_description="Settlement dan rekonsiliasi transaksi harian (data walkthrough).",
        status="final",
        finalised_at=now_utc().replace(microsecond=0) - timedelta(days=1),
        main_location_id=main.id,
        main_floor="Lt. 10 - Ruang Operasi",
        alt_location_id=alt.id,
        alt_floor="Lt. 3 - Ruang Settlement",
        bcm_coordinator_id=owner.id,
        created_by_id=owner.id,
    )
    for seq, (name, mtd, codes) in enumerate(FUNCTIONS, 1):
        fn = BiancaFunction(seq=seq, name=name, expected_mtd=mtd, category=_category(mtd))
        for slot, code in enumerate(codes, 1):
            app = apps[code]
            fn.it_dependencies.append(
                BiancaItDependency(
                    seq=slot,
                    application_id=app.id,
                    application_name=app.application_name,
                    rto=f"{app.rto_hours} hrs",
                )
            )
        bia.functions.append(fn)
    db.session.add(bia)
    db.session.flush()
    return bia


def seed(owner: User) -> list[str]:
    """Make the walkthrough data. Returns one line per thing made, for the command's output."""
    codes = rbac.permission_codes(owner)
    missing = [c for c in ("bianca.create", "bcp.access", "bcp.create") if c not in codes]
    if missing:
        raise WalkthroughError(
            f"The owner needs {', '.join(missing)} (the bcm_user or administrator role)."
        )
    if walkthrough_bias():
        raise WalkthroughError("The walkthrough data is already there. Run with --reset first.")
    out = []
    config.seed()
    places, made_places = _buildings()
    if not places:
        raise WalkthroughError("No approved office building, and the DUMMY ones could not be made.")
    apps, made_apps = _applications()
    out += [line for line in (made_places, made_apps) if line]
    if signer := _ensure_signer(owner):
        out.append(f"Signer {signer.email} made (no password; for the sign-off steps only)")
    db.session.commit()

    if owner.org_group:
        draft = _draft_bia(owner, places, apps)
        db.session.commit()
        out.append(
            f"Draft BIA {draft.ref_no} of {owner.org_group}: complete, ready to Submit"
            f" (/bianca/manage/{draft.id})"
        )
    else:
        # A BIA is always of its coordinator's own Group (the profile's).
        out.append(
            "No draft BIA: the owner's profile has no Group. Set the directorate, sub directorate"
            " and Group in Administration > Users, then run again with --reset."
        )
    final = _final_bia(owner, places, apps)
    db.session.commit()
    out.append(
        f"Final BIA {final.ref_no} of {WALK_GROUP}: waiting to start in BCP > Manage, with"
        f" locations {final.main_location.name} / {final.alt_location.name}"
    )
    return out
