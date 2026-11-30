"""BCP > Manage: the business continuity plan of a Group, made from its final BIA.

As the BCP of the production BIANCA: a summary of the BIA (copied when the BCP is made, so it
never changes by itself), one table of scenario procedures per workaround condition, and the
extra fields per business function some conditions ask for (Kondisi 2: Core and Other System).
"""

from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    JSON,
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    Integer,
    LargeBinary,
    Numeric,
    String,
    Text,
    func,
)
from sqlalchemy.dialects import mysql
from sqlalchemy.orm import Mapped, deferred, mapped_column, relationship

from ...extensions import db

# A Group has one plan in these statuses at most (enforced in services/bcp/plans.py).
STATUSES = ("draft", "in_approval", "final", "invalid", "cancelled", "superseded")
ENDED = ("invalid", "cancelled", "superseded")


class BcpPlan(db.Model):  # type: ignore[name-defined]  # db.Model is dynamic
    __tablename__ = "bcp_plans"

    id: Mapped[int] = mapped_column(primary_key=True)
    ref_no: Mapped[str] = mapped_column(String(20), unique=True)
    name: Mapped[str] = mapped_column(String(255))
    config_version_id: Mapped[int | None] = mapped_column(ForeignKey("bcp_config_versions.id"))
    bia_assessment_id: Mapped[int | None] = mapped_column(
        ForeignKey("bianca_assessments.id", ondelete="SET NULL"), index=True
    )
    bia_ref_no: Mapped[str | None] = mapped_column(String(20))
    bia_finalised_at: Mapped[datetime | None] = mapped_column(DateTime)
    directorate: Mapped[str | None] = mapped_column(String(255), index=True)
    sub_directorate: Mapped[str | None] = mapped_column(String(255), index=True)
    org_group: Mapped[str | None] = mapped_column(String(255), index=True)
    group_description: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(16), default="draft", server_default="draft")
    doc_version: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    renewal_of_id: Mapped[int | None] = mapped_column(ForeignKey("bcp_plans.id"))
    coordinator_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), index=True)
    alternate_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), index=True)
    invalid_reason: Mapped[str | None] = mapped_column(Text)
    # The signer the coordinator picked per sign-off step ({step_code: user_id}), while a draft.
    signoff_users: Mapped[dict | None] = mapped_column(JSON)
    # Template ver.23 (Rencana 5, D76): Bab 3 locations, Lampiran 5 escalation, the Proposal.
    locations: Mapped[dict | None] = mapped_column(JSON)
    escalation: Mapped[dict | None] = mapped_column(JSON)
    proposal: Mapped[dict | None] = mapped_column(JSON)
    # Per-BCP options of a condition (D70): {condition_code: {"priority_unit": bool}}.
    condition_options: Mapped[dict | None] = mapped_column(JSON)
    # The sign-off step whose turn it is while in approval (bcp_signoffs.step_code).
    pending_step: Mapped[str | None] = mapped_column(String(40))
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime)
    finalised_at: Mapped[datetime | None] = mapped_column(DateTime)
    revision: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    created_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    updated_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now()
    )

    functions: Mapped[list["BcpFunction"]] = relationship(
        order_by="BcpFunction.seq", cascade="all, delete-orphan"
    )
    workarounds: Mapped[list["BcpWorkaround"]] = relationship(
        order_by="(BcpWorkaround.condition_code, BcpWorkaround.seq)",
        cascade="all, delete-orphan",
    )
    attachments: Mapped[list["BcpAttachment"]] = relationship(
        order_by="BcpAttachment.id", cascade="all, delete-orphan"
    )
    events: Mapped[list["BcpEvent"]] = relationship(
        order_by="BcpEvent.id", cascade="all, delete-orphan"
    )
    signoffs: Mapped[list["BcpSignoff"]] = relationship(
        order_by="BcpSignoff.seq", cascade="all, delete-orphan"
    )
    people: Mapped[list["BcpPerson"]] = relationship(
        order_by="BcpPerson.seq", cascade="all, delete-orphan"
    )
    contacts: Mapped[list["BcpContact"]] = relationship(
        order_by="BcpContact.seq", cascade="all, delete-orphan"
    )
    readiness: Mapped[list["BcpReadinessItem"]] = relationship(
        order_by="BcpReadinessItem.seq", cascade="all, delete-orphan"
    )

    @property
    def in_revision(self) -> bool:
        """True while back in draft after an approver returned the BCP for changes."""
        return self.status == "draft" and any(s.status == "rejected" for s in self.signoffs)

    history: Mapped[list["BcpHistory"]] = relationship(
        order_by="BcpHistory.seq", cascade="all, delete-orphan"
    )


class BcpFunction(db.Model):  # type: ignore[name-defined]  # db.Model is dynamic
    """A business function of the BIA, as the BCP copied it, with the BCP's own fields."""

    __tablename__ = "bcp_functions"

    id: Mapped[int] = mapped_column(primary_key=True)
    plan_id: Mapped[int] = mapped_column(ForeignKey("bcp_plans.id", ondelete="CASCADE"), index=True)
    seq: Mapped[int] = mapped_column(Integer)
    source_function_id: Mapped[int | None] = mapped_column(Integer)
    name: Mapped[str] = mapped_column(String(255))
    category: Mapped[str | None] = mapped_column(String(32))
    expected_mtd: Mapped[str | None] = mapped_column(String(16))
    mtd_hours: Mapped[Decimal | None] = mapped_column(Numeric(10, 2))
    # [{application_id, name, rto, rto_hours, is_other}]: RTO from the application master (SCCA).
    apps: Mapped[list | None] = mapped_column(JSON)
    in_bia: Mapped[bool] = mapped_column(Boolean, default=True, server_default="1")
    # {condition_code: {column_code: text}}: the condition's extra fields for this function.
    fields: Mapped[dict | None] = mapped_column(JSON)
    # Copied from the BIA (Lampiran 14 default); the rest is the unit's (Bab 5.1, Lampiran 14).
    staff_required: Mapped[int | None] = mapped_column(Integer)
    recovery_priority: Mapped[int | None] = mapped_column(Integer)
    recovery_order: Mapped[int | None] = mapped_column(Integer)
    recovery_unit: Mapped[str | None] = mapped_column(String(255))
    min_staff: Mapped[int | None] = mapped_column(Integer)
    skills: Mapped[str | None] = mapped_column(Text)
    staff_note: Mapped[str | None] = mapped_column(Text)


class BcpWorkaround(db.Model):  # type: ignore[name-defined]  # db.Model is dynamic
    """One procedure row of a condition: copied from the scenario master, then the unit's."""

    __tablename__ = "bcp_workarounds"

    id: Mapped[int] = mapped_column(primary_key=True)
    plan_id: Mapped[int] = mapped_column(ForeignKey("bcp_plans.id", ondelete="CASCADE"), index=True)
    condition_code: Mapped[str] = mapped_column(String(40))
    seq: Mapped[int] = mapped_column(Integer)
    scenario_code: Mapped[str | None] = mapped_column(String(40))
    scenario_name: Mapped[str] = mapped_column(String(255))
    # Null for a row the unit added itself.
    procedure_code: Mapped[str | None] = mapped_column(String(40))
    procedure: Mapped[str] = mapped_column(Text)
    form: Mapped[str | None] = mapped_column(Text)
    pic: Mapped[str] = mapped_column(Text)
    # "all" (every business critical function) or a list of BcpFunction ids.
    functions: Mapped[str | list | None] = mapped_column(JSON)


class BcpAttachment(db.Model):  # type: ignore[name-defined]  # db.Model is dynamic
    """A file kept with a BCP (the optional BCP appendix document)."""

    __tablename__ = "bcp_attachments"

    id: Mapped[int] = mapped_column(primary_key=True)
    plan_id: Mapped[int] = mapped_column(ForeignKey("bcp_plans.id", ondelete="CASCADE"), index=True)
    purpose: Mapped[str] = mapped_column(String(32))
    filename: Mapped[str] = mapped_column(String(255))
    content_type: Mapped[str] = mapped_column(String(100))
    size: Mapped[int] = mapped_column(Integer)
    sha256: Mapped[str] = mapped_column(String(64))
    data: Mapped[bytes] = deferred(
        mapped_column(LargeBinary().with_variant(mysql.MEDIUMBLOB(), "mysql"), nullable=False)
    )
    uploaded_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class BcpEvent(db.Model):  # type: ignore[name-defined]  # db.Model is dynamic
    """What happened to a BCP: created, saved, submitted, ... (the Workflow History)."""

    __tablename__ = "bcp_events"

    id: Mapped[int] = mapped_column(primary_key=True)
    plan_id: Mapped[int] = mapped_column(ForeignKey("bcp_plans.id", ondelete="CASCADE"), index=True)
    action: Mapped[str] = mapped_column(String(24))
    actor_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    detail: Mapped[dict | None] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class BcpSignoff(db.Model):  # type: ignore[name-defined]  # db.Model is dynamic
    """One sign-off step of a submitted BCP, as its configuration and the coordinator set it at
    Submit. The approval module (Claudio) records the decisions."""

    __tablename__ = "bcp_signoffs"

    id: Mapped[int] = mapped_column(primary_key=True)
    plan_id: Mapped[int] = mapped_column(ForeignKey("bcp_plans.id", ondelete="CASCADE"), index=True)
    seq: Mapped[int] = mapped_column(Integer)
    step_code: Mapped[str] = mapped_column(String(40))
    step_group: Mapped[str] = mapped_column(String(16))
    title: Mapped[str] = mapped_column(String(255))
    signer_mode: Mapped[str] = mapped_column(String(16))
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    name: Mapped[str | None] = mapped_column(String(255))
    position: Mapped[str | None] = mapped_column(String(255))
    required: Mapped[bool] = mapped_column(Boolean, default=True, server_default="1")
    # pending | approved | rejected | closed; None for an optional step nobody signs.
    status: Mapped[str | None] = mapped_column(String(16))
    pending_since: Mapped[datetime | None] = mapped_column(DateTime)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime)
    note: Mapped[str | None] = mapped_column(Text)
    on_behalf_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    evidence_attachment_id: Mapped[int | None] = mapped_column(
        ForeignKey("bcp_attachments.id", ondelete="SET NULL")
    )

    on_behalf_by = relationship("User", foreign_keys=[on_behalf_by_id])
    evidence_attachment = relationship("BcpAttachment", foreign_keys=[evidence_attachment_id])


def _plan_id() -> Mapped[int]:
    return mapped_column(ForeignKey("bcp_plans.id", ondelete="CASCADE"), index=True)


class BcpPerson(db.Model):  # type: ignore[name-defined]  # db.Model is dynamic
    """Lampiran 1-4: IMT and RTF members (with their crisis role) and the staff at the
    alternate and main locations. Picked from Users or typed (D28)."""

    __tablename__ = "bcp_people"

    id: Mapped[int] = mapped_column(primary_key=True)
    plan_id: Mapped[int] = _plan_id()
    seq: Mapped[int] = mapped_column(Integer)
    # imt | rtf | staff_alt | staff_main
    team: Mapped[str] = mapped_column(String(16))
    # A role code of the team in BCP configuration > Crisis teams (lead, alternate, member).
    crisis_role: Mapped[str | None] = mapped_column(String(40))
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    name: Mapped[str] = mapped_column(String(255))
    position: Mapped[str | None] = mapped_column(String(255))
    phone_mobile: Mapped[str | None] = mapped_column(String(255))
    phone_office: Mapped[str | None] = mapped_column(String(255))


class BcpContact(db.Model):  # type: ignore[name-defined]  # db.Model is dynamic
    """Lampiran 6 (internal), 7 (external) and 13 (emergency numbers)."""

    __tablename__ = "bcp_contacts"

    id: Mapped[int] = mapped_column(primary_key=True)
    plan_id: Mapped[int] = _plan_id()
    seq: Mapped[int] = mapped_column(Integer)
    kind: Mapped[str] = mapped_column(String(16))
    name: Mapped[str] = mapped_column(String(255))
    organization: Mapped[str | None] = mapped_column(String(255))
    service: Mapped[str | None] = mapped_column(String(255))
    phone_mobile: Mapped[str | None] = mapped_column(String(255))
    phone_office: Mapped[str | None] = mapped_column(String(255))
    fax: Mapped[str | None] = mapped_column(String(255))
    email: Mapped[str | None] = mapped_column(String(255))
    # config | bia | manual
    source: Mapped[str] = mapped_column(String(16), default="manual", server_default="manual")


class BcpReadinessItem(db.Model):  # type: ignore[name-defined]  # db.Model is dynamic
    """Lampiran 11 (needs at the alternate location) and 12 (readiness checklist items)."""

    __tablename__ = "bcp_readiness_items"

    id: Mapped[int] = mapped_column(primary_key=True)
    plan_id: Mapped[int] = _plan_id()
    seq: Mapped[int] = mapped_column(Integer)
    # need | checklist
    kind: Mapped[str] = mapped_column(String(16))
    category: Mapped[str | None] = mapped_column(String(40))
    item: Mapped[str] = mapped_column(String(255))
    note: Mapped[str | None] = mapped_column(Text)
    quantity: Mapped[str | None] = mapped_column(String(255))
    source: Mapped[str] = mapped_column(String(16), default="manual", server_default="manual")


class BcpHistory(db.Model):  # type: ignore[name-defined]  # db.Model is dynamic
    """Histori dokumen: one row per version of the document (the cover's history table)."""

    __tablename__ = "bcp_history"

    id: Mapped[int] = mapped_column(primary_key=True)
    plan_id: Mapped[int] = _plan_id()
    seq: Mapped[int] = mapped_column(Integer)
    version_label: Mapped[str] = mapped_column(String(255))
    date: Mapped[date] = mapped_column(Date)
    changed_sections: Mapped[str] = mapped_column(Text)
    revised_by: Mapped[str] = mapped_column(String(255))
