"""RA assessments: one per location per cycle, its hazard ratings and the sign-off workflow."""

from __future__ import annotations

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
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects import mysql
from sqlalchemy.orm import Mapped, deferred, mapped_column, relationship

from ...extensions import db
from .config import RaFormulaVersion, RaHazard
from .location import RaLocation


class RaAssessment(db.Model):
    __tablename__ = "ra_assessments"
    # One RA per building per period, except a Structural change after the period's RA is final
    # (services/ra/assessments.py:_check_period), so the database can't enforce it.

    id: Mapped[int] = mapped_column(primary_key=True)
    formula_version_id: Mapped[int] = mapped_column(ForeignKey("ra_formula_versions.id"))
    location_id: Mapped[int] = mapped_column(ForeignKey("ra_locations.id"), index=True)

    ref_no: Mapped[str | None] = mapped_column(String(20), unique=True)
    period_year: Mapped[int] = mapped_column(Integer, index=True)
    # Why the RA is made: a code of constants.REASONS (annual_review, new_building, …).
    reason: Mapped[str | None] = mapped_column(String(20))
    assessment_date: Mapped[date | None] = mapped_column(Date)
    due_date: Mapped[date | None] = mapped_column(Date)
    # An Annual review renews this final RA (the building's last one when it was made).
    renewal_of_id: Mapped[int | None] = mapped_column(
        ForeignKey("ra_assessments.id", ondelete="SET NULL"), index=True
    )
    # The location incident team: BCM Tools users, with their names copied for the reports.
    lic_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    lic_name: Mapped[str | None] = mapped_column(String(255))
    lic_phone: Mapped[str | None] = mapped_column(String(64))
    licom_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    licom_name: Mapped[str | None] = mapped_column(String(255))
    licom_phone: Mapped[str | None] = mapped_column(String(64))

    status: Mapped[str] = mapped_column(
        String(16), default="draft", server_default="draft", index=True
    )
    # Assessment windows (services/ra/windows.py), as SCCA's: the window or exception the RA
    # was started under, and its last day to change and submit.
    window_id: Mapped[int | None] = mapped_column(
        ForeignKey("ra_assessment_windows.id", ondelete="SET NULL"), index=True
    )
    window_exception_id: Mapped[int | None] = mapped_column(
        ForeignKey("ra_window_exceptions.id", ondelete="SET NULL"), index=True
    )
    edit_until: Mapped[date | None] = mapped_column(Date)
    # The role whose signer is up next while in sign-off.
    current_signoff_role: Mapped[str | None] = mapped_column(String(32))
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime)
    submitted_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    approved_at: Mapped[datetime | None] = mapped_column(DateTime)
    # The building was new and waiting for approval when the RA was submitted: its version's
    # building_pending steps sign too (signoff.steps_of). Ignored while the RA is a draft.
    building_pending: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    # The building's profile (contacts, occupants, recovery team, call tree) as it was at the
    # final approval: an approved RA's PDF and Excel show it, not today's profile. Cleared when
    # the RA goes back to draft. JSON without DEFAULT (MySQL).
    profile_snapshot: Mapped[dict | None] = mapped_column(JSON)
    # Brought in from a signed workbook by Administration > RA migration (as SCCA's): when, by
    # which run, and the day its last signer signed on paper (a final one).
    migrated_at: Mapped[datetime | None] = mapped_column(DateTime)
    migration_run_id: Mapped[int | None] = mapped_column(
        ForeignKey("ra_migration_runs.id", ondelete="SET NULL"), index=True
    )
    approved_outside_on: Mapped[date | None] = mapped_column(Date)
    # The latest return to draft, shown until the assessment is submitted again.
    returned_at: Mapped[datetime | None] = mapped_column(DateTime)
    returned_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    returned_comment: Mapped[str | None] = mapped_column(Text)
    # A returned RA is Need revision until its assessor accepts the notice (In revision): it
    # can't be edited before, and the assessor is reminded once each working day.
    revision_accepted_at: Mapped[datetime | None] = mapped_column(DateTime)
    revision_accepted_by_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    revision_reminded_at: Mapped[datetime | None] = mapped_column(DateTime)

    rated_count: Mapped[int] = mapped_column(Integer, default=0)
    highest_gross_level: Mapped[str | None] = mapped_column(String(8))
    highest_residual_level: Mapped[str | None] = mapped_column(String(8), index=True)
    calculated_at: Mapped[datetime | None] = mapped_column(DateTime)

    created_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    updated_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now()
    )

    formula_version: Mapped[RaFormulaVersion] = relationship()
    window = relationship("RaAssessmentWindow", foreign_keys=[window_id])
    window_exception = relationship("RaWindowException", foreign_keys=[window_exception_id])
    location: Mapped[RaLocation] = relationship(back_populates="assessments")
    created_by = relationship("User", foreign_keys=[created_by_id])
    updated_by = relationship("User", foreign_keys=[updated_by_id])
    submitted_by = relationship("User", foreign_keys=[submitted_by_id])
    returned_by = relationship("User", foreign_keys=[returned_by_id])
    revision_accepted_by = relationship("User", foreign_keys=[revision_accepted_by_id])
    lic_user = relationship("User", foreign_keys=[lic_user_id])
    licom_user = relationship("User", foreign_keys=[licom_user_id])
    renewal_of = relationship("RaAssessment", remote_side=[id], foreign_keys=[renewal_of_id])
    ratings: Mapped[list[RaRating]] = relationship(cascade="all, delete-orphan")
    signoffs: Mapped[list[RaSignoff]] = relationship(cascade="all, delete-orphan")
    signoff_events: Mapped[list[RaSignoffEvent]] = relationship(
        order_by="RaSignoffEvent.id", cascade="all, delete-orphan"
    )
    # Review comments on its tabs, kept after a rejection (the assessor reads them while revising).
    comments: Mapped[list[RaComment]] = relationship(
        order_by="RaComment.id", cascade="all, delete-orphan"
    )


class RaRating(db.Model):
    __tablename__ = "ra_ratings"
    __table_args__ = (UniqueConstraint("assessment_id", "hazard_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    assessment_id: Mapped[int] = mapped_column(ForeignKey("ra_assessments.id", ondelete="CASCADE"))
    hazard_id: Mapped[int] = mapped_column(ForeignKey("ra_hazards.id"))

    historical: Mapped[int | None] = mapped_column(SmallInteger)
    probability: Mapped[int | None] = mapped_column(SmallInteger)
    monetary: Mapped[int | None] = mapped_column(SmallInteger)
    human: Mapped[int | None] = mapped_column(SmallInteger)
    reputation: Mapped[int | None] = mapped_column(SmallInteger)
    infrastructure: Mapped[int | None] = mapped_column(SmallInteger)
    mitigation: Mapped[str | None] = mapped_column(Text)
    residual_probability: Mapped[int | None] = mapped_column(SmallInteger)
    residual_monetary: Mapped[int | None] = mapped_column(SmallInteger)
    residual_human: Mapped[int | None] = mapped_column(SmallInteger)
    residual_reputation: Mapped[int | None] = mapped_column(SmallInteger)
    residual_infrastructure: Mapped[int | None] = mapped_column(SmallInteger)
    action_plan: Mapped[str | None] = mapped_column(Text)
    # The years the assessor reviewed the hazard's past occurrences over (DIBI, WHO, OpenAQ on
    # the hazard page), from and to, both included. Empty: the last RaSettings.dibi_years years.
    review_from_year: Mapped[int | None] = mapped_column(SmallInteger)
    review_to_year: Mapped[int | None] = mapped_column(SmallInteger)
    # No longer asked for or shown (2 Nov 2026); kept so earlier values are not lost.
    cim_ref_no: Mapped[str | None] = mapped_column(String(64))

    # Computed on save. The residual probability is the after-mitigation input itself.
    gross_probability: Mapped[int | None] = mapped_column(SmallInteger)
    gross_impact: Mapped[int | None] = mapped_column(SmallInteger)
    gross_level: Mapped[str | None] = mapped_column(String(8))
    residual_impact: Mapped[int | None] = mapped_column(SmallInteger)
    residual_level: Mapped[str | None] = mapped_column(String(8))

    hazard: Mapped[RaHazard] = relationship()


class RaSignoff(db.Model):
    """One sign-off role: the BCM Tools user assigned to it and, once given, the approval.
    `name` keeps the signer's name as assigned; `signed_on` is the approval date."""

    __tablename__ = "ra_signoffs"
    __table_args__ = (UniqueConstraint("assessment_id", "role"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    assessment_id: Mapped[int] = mapped_column(ForeignKey("ra_assessments.id", ondelete="CASCADE"))
    role: Mapped[str] = mapped_column(String(32))
    signer_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    name: Mapped[str | None] = mapped_column(String(255))
    designation: Mapped[str | None] = mapped_column(String(255))
    # The signer's Sub Directorate (their department when HR has none), copied from their
    # profile when they are picked, as SCCA's `sub_dir`: the report keeps it if the profile changes.
    sub_directorate: Mapped[str | None] = mapped_column(String(255))
    signed_on: Mapped[date | None] = mapped_column(Date)
    approved_at: Mapped[datetime | None] = mapped_column(DateTime)
    # Who pressed Approve: the signer, or ra.manage on their behalf.
    approved_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    comment: Mapped[str | None] = mapped_column(Text)
    # The reminder clock of the waiting step (services/ra/reminders.py), like SCCA. Cleared
    # when the assessment is submitted again or returned.
    reminders_sent: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    last_reminded_at: Mapped[datetime | None] = mapped_column(DateTime)
    escalated_at: Mapped[datetime | None] = mapped_column(DateTime)
    # Approved on the signer's behalf (ra.manage): the signer's email or memo, kept with the RA.
    evidence_id: Mapped[int | None] = mapped_column(
        ForeignKey("ra_attachments.id", ondelete="SET NULL")
    )

    signer = relationship("User", foreign_keys=[signer_id])
    approved_by = relationship("User", foreign_keys=[approved_by_id])
    evidence = relationship("RaAttachment", foreign_keys=[evidence_id])


class RaComment(db.Model):  # type: ignore[name-defined]  # db.Model is dynamic
    """A review comment on one tab of an RA, written while it is in approval (as SCCA's
    SccaComment). `author_role` is the step the author signs (or "admin" for BCM)."""

    __tablename__ = "ra_comments"

    id: Mapped[int] = mapped_column(primary_key=True)
    assessment_id: Mapped[int] = mapped_column(
        ForeignKey("ra_assessments.id", ondelete="CASCADE"), index=True
    )
    tab: Mapped[str] = mapped_column(String(20))
    body: Mapped[str] = mapped_column(Text)
    author_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    author_role: Mapped[str | None] = mapped_column(String(40))
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    author = relationship("User")
    assessment: Mapped[RaAssessment] = relationship(viewonly=True)


class RaSignoffEvent(db.Model):
    """The sign-off history: submitted, approved (per role), returned and signer changed
    (reassigned), with comments. `for_user` is the signer an approval was given for (on their
    behalf) or the signer a step was taken from; `to_user` the signer it moved to."""

    __tablename__ = "ra_signoff_events"

    id: Mapped[int] = mapped_column(primary_key=True)
    assessment_id: Mapped[int] = mapped_column(
        ForeignKey("ra_assessments.id", ondelete="CASCADE"), index=True
    )
    action: Mapped[str] = mapped_column(String(16))
    role: Mapped[str | None] = mapped_column(String(32))
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    comment: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    for_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    to_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    attachment_id: Mapped[int | None] = mapped_column(
        ForeignKey("ra_attachments.id", ondelete="SET NULL")
    )

    user = relationship("User", foreign_keys=[user_id])
    for_user = relationship("User", foreign_keys=[for_user_id])
    to_user = relationship("User", foreign_keys=[to_user_id])
    attachment = relationship("RaAttachment", foreign_keys=[attachment_id])
    assessment: Mapped[RaAssessment] = relationship(viewonly=True)

    @property
    def on_behalf(self) -> bool:
        return self.action == "approved" and self.for_user_id is not None


class RaAttachment(db.Model):
    """A file kept with an RA: the evidence for an approval on the signer's behalf, as SCCA."""

    __tablename__ = "ra_attachments"

    id: Mapped[int] = mapped_column(primary_key=True)
    assessment_id: Mapped[int] = mapped_column(
        ForeignKey("ra_assessments.id", ondelete="CASCADE"), index=True
    )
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

    uploaded_by = relationship("User")


class RaNotice(db.Model):
    """A renewal or overdue notice sent for an approved assessment, so each goes out once."""

    __tablename__ = "ra_notices"

    id: Mapped[int] = mapped_column(primary_key=True)
    assessment_id: Mapped[int] = mapped_column(
        ForeignKey("ra_assessments.id", ondelete="CASCADE"), index=True
    )
    kind: Mapped[str] = mapped_column(String(20))
    sent_at: Mapped[datetime] = mapped_column(DateTime)
    email_outbox_id: Mapped[int | None] = mapped_column(Integer)


class RaSettings(db.Model):
    """Reminder, escalation and renewal-notice rules, like SCCA's. One row, edited in
    Administration > RA configuration > Reminders."""

    __tablename__ = "ra_settings"

    id: Mapped[int] = mapped_column(primary_key=True)
    reminders_enabled: Mapped[bool] = mapped_column(Boolean, default=True, server_default="1")
    reminder_after_days: Mapped[int] = mapped_column(Integer, default=3, server_default="3")
    reminder_every_days: Mapped[int] = mapped_column(Integer, default=2, server_default="2")
    escalate_after_days: Mapped[int] = mapped_column(Integer, default=7, server_default="7")
    # JSON columns without DEFAULT (MySQL limitation); Python defaults used on insert.
    extra_escalation_emails: Mapped[list] = mapped_column(JSON, default=list)
    renewal_notice_days: Mapped[list | None] = mapped_column(JSON, default=lambda: [90, 30, 7])
    overdue_repeat_days: Mapped[int] = mapped_column(Integer, default=30, server_default="30")
    window_start_hour: Mapped[int] = mapped_column(Integer, default=8, server_default="8")
    window_end_hour: Mapped[int] = mapped_column(Integer, default=17, server_default="17")
    # A declared disaster waiting for approval: the approvers are reminded every N hours and
    # BCM is told after M hours, at any hour (buildings follow the sign-off rules above).
    incident_reminder_hours: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    incident_escalate_hours: Mapped[int] = mapped_column(Integer, default=4, server_default="4")
    # The former assessment period per module, converted into assessment windows (migration);
    # read only, kept until a later release so an older one still runs after a rollback.
    assessment_period: Mapped[dict | None] = mapped_column(JSON)
    # BMKG earthquakes (services/ra/bmkg.py, Sites configuration > Earthquakes): kept from this
    # magnitude, or when felt; BCM is emailed when a building or branch is within the radius.
    bmkg_enabled: Mapped[bool] = mapped_column(Boolean, default=True, server_default="1")
    bmkg_min_magnitude: Mapped[Decimal] = mapped_column(
        Numeric(3, 1), default=Decimal("5.0"), server_default="5.0"
    )
    bmkg_polled_at: Mapped[datetime | None] = mapped_column(DateTime)
    bmkg_poll_error: Mapped[str | None] = mapped_column(Text)
    # Past disasters from BNPB's DIBI (services/ra/dibi.py, Sites configuration > Past disasters):
    # read every N days, the last N years, and which DIBI category counts for which hazard.
    dibi_enabled: Mapped[bool] = mapped_column(Boolean, default=True, server_default="1")
    dibi_every_days: Mapped[int] = mapped_column(Integer, default=7, server_default="7")
    dibi_years: Mapped[int] = mapped_column(Integer, default=10, server_default="10")
    dibi_hazards: Mapped[dict | None] = mapped_column(JSON)
    # The hazard BMKG's earthquakes count as (Master hazard); null: the one named for them.
    quake_hazard: Mapped[str | None] = mapped_column(String(8))
    dibi_synced_at: Mapped[datetime | None] = mapped_column(DateTime)
    dibi_tried_at: Mapped[datetime | None] = mapped_column(DateTime)
    dibi_error: Mapped[str | None] = mapped_column(Text)
    # WHO's Disease Outbreak News (services/ra/outbreaks.py): read daily, counted for one hazard.
    who_enabled: Mapped[bool] = mapped_column(Boolean, default=True, server_default="1")
    who_hazard: Mapped[str] = mapped_column(String(8), default="H11", server_default="H11")
    who_synced_at: Mapped[datetime | None] = mapped_column(DateTime)
    who_tried_at: Mapped[datetime | None] = mapped_column(DateTime)
    who_error: Mapped[str | None] = mapped_column(Text)
    # OpenAQ's PM2.5 near each building (services/ra/air_quality.py): days whose average is above
    # the threshold (55.4 µg/m³, ISPU "Tidak sehat") count for one hazard, re-read every N days.
    openaq_enabled: Mapped[bool] = mapped_column(Boolean, default=True, server_default="1")
    openaq_hazard: Mapped[str] = mapped_column(String(8), default="H10", server_default="H10")
    openaq_threshold: Mapped[Decimal] = mapped_column(
        Numeric(6, 1), default=Decimal("55.4"), server_default="55.4"
    )
    openaq_every_days: Mapped[int] = mapped_column(Integer, default=7, server_default="7")
    openaq_tried_at: Mapped[datetime | None] = mapped_column(DateTime)
    openaq_error: Mapped[str | None] = mapped_column(Text)
    # BMKG's weather early warnings (services/ra/weather.py): read every 10 minutes with the
    # earthquake poll, kept as history, counted for one hazard (H06, Cuaca ekstrem).
    weather_enabled: Mapped[bool] = mapped_column(Boolean, default=True, server_default="1")
    weather_hazard: Mapped[str] = mapped_column(String(8), default="H06", server_default="H06")
    weather_polled_at: Mapped[datetime | None] = mapped_column(DateTime)
    weather_tried_at: Mapped[datetime | None] = mapped_column(DateTime)
    weather_poll_error: Mapped[str | None] = mapped_column(Text)
    # WAQI's air quality stations (services/ra/waqi.py), read live and never stored: a building
    # within waqi_radius_km of a station whose AQI is waqi_threshold or more is affected.
    waqi_radius_km: Mapped[Decimal] = mapped_column(
        Numeric(5, 1), default=Decimal("5.0"), server_default="5.0"
    )
    waqi_threshold: Mapped[int] = mapped_column(Integer, default=101, server_default="101")
    # GDELT (services/ra/gdelt.py): disaster news on the building map (GKG themes per hazard,
    # read every hour, a building within gdelt_radius_km of a news place is listed) and the
    # hazard page's history (DOC 2.0 keywords per hazard, Indonesian sources, each city read
    # every gdelt_every_days days). Null themes or keywords: the defaults.
    gdelt_enabled: Mapped[bool] = mapped_column(Boolean, default=True, server_default="1")
    # No longer used since 24 Nov 2026: the map has incident news only (gdelt_incident_radius_km).
    gdelt_radius_km: Mapped[Decimal] = mapped_column(
        Numeric(5, 1), default=Decimal("10.0"), server_default="10.0"
    )
    gdelt_every_days: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    # The radius around a news place of an incident hazard (an incident is local).
    gdelt_incident_radius_km: Mapped[Decimal] = mapped_column(
        Numeric(5, 1), default=Decimal("2.0"), server_default="2.0"
    )
    gdelt_themes: Mapped[dict | None] = mapped_column(JSON)
    gdelt_keywords: Mapped[dict | None] = mapped_column(JSON)
    gdelt_polled_at: Mapped[datetime | None] = mapped_column(DateTime)
    gdelt_tried_at: Mapped[datetime | None] = mapped_column(DateTime)
    gdelt_poll_error: Mapped[str | None] = mapped_column(Text)
    gdelt_history_at: Mapped[datetime | None] = mapped_column(DateTime)
    gdelt_history_error: Mapped[str | None] = mapped_column(Text)
    # Media Cloud (services/ra/mediacloud.py): the news archive since 2016 as the hazard page's
    # history of each incident hazard (its keywords and the city in the headline, Indonesian
    # news), each city read again every mediacloud_every_days days. Collections: Media Cloud's
    # collection ids to search (null: every source, Indonesian language). Needs
    # MEDIACLOUD_API_KEY.
    mediacloud_enabled: Mapped[bool] = mapped_column(Boolean, default=True, server_default="1")
    mediacloud_every_days: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    mediacloud_collections: Mapped[list | None] = mapped_column(JSON)
    mediacloud_history_at: Mapped[datetime | None] = mapped_column(DateTime)
    mediacloud_history_error: Mapped[str | None] = mapped_column(Text)
    # After HTTP 429 (or a Retry-After) no request is sent before this moment.
    mediacloud_wait_until: Mapped[datetime | None] = mapped_column(DateTime)
    # NASA FIRMS (services/ra/firms.py): fire hotspots over Indonesia on the building map (read
    # every hour, kept 7 days, a building within firms_radius_km is listed) and each building's
    # daily count as the hazard page's history (firms_hazard, H09), the past year read once and
    # then every firms_every_days days. Null sources: the defaults. Needs FIRMS_MAP_KEY.
    firms_enabled: Mapped[bool] = mapped_column(Boolean, default=True, server_default="1")
    firms_radius_km: Mapped[Decimal] = mapped_column(
        Numeric(5, 1), default=Decimal("5.0"), server_default="5.0"
    )
    firms_hazard: Mapped[str] = mapped_column(String(8), default="H09", server_default="H09")
    firms_sources: Mapped[list | None] = mapped_column(JSON)
    firms_confidence: Mapped[str] = mapped_column(
        String(8), default="nominal", server_default="nominal"
    )
    firms_every_days: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    firms_polled_at: Mapped[datetime | None] = mapped_column(DateTime)
    firms_tried_at: Mapped[datetime | None] = mapped_column(DateTime)
    firms_poll_error: Mapped[str | None] = mapped_column(Text)
    firms_history_at: Mapped[datetime | None] = mapped_column(DateTime)
    firms_history_error: Mapped[str | None] = mapped_column(Text)
    # GDACS (services/ra/gdacs.py): disaster alerts over Indonesia on the building map (read
    # every hour, the last 7 days) and kept for good as the hazard page's history (the past year
    # read once, back to gdacs_held_from). A building within gdacs_radius_km of an alert is
    # listed. gdacs_hazards maps GDACS's event types to RA hazards (null: the defaults).
    gdacs_enabled: Mapped[bool] = mapped_column(Boolean, default=True, server_default="1")
    gdacs_radius_km: Mapped[Decimal] = mapped_column(
        Numeric(5, 1), default=Decimal("100.0"), server_default="100.0"
    )
    gdacs_hazards: Mapped[dict | None] = mapped_column(JSON)
    # The event types shown on the map and the hazard page (null: all of them).
    gdacs_types: Mapped[list | None] = mapped_column(JSON)
    gdacs_polled_at: Mapped[datetime | None] = mapped_column(DateTime)
    gdacs_tried_at: Mapped[datetime | None] = mapped_column(DateTime)
    gdacs_poll_error: Mapped[str | None] = mapped_column(Text)
    gdacs_held_from: Mapped[date | None] = mapped_column(Date)
    gdacs_history_at: Mapped[datetime | None] = mapped_column(DateTime)
    gdacs_history_error: Mapped[str | None] = mapped_column(Text)
    # The disasters and incidents declared in SPAPM's Sites app (services/ra/sites_events.py, RA
    # configuration > Past disasters): read every sites_events_every_minutes minutes from the last
    # good read (sites_events_read_at), and in full once a day (sites_events_full_at). Needs
    # SITES_URL and the shared key.
    sites_events_enabled: Mapped[bool] = mapped_column(Boolean, default=True, server_default="1")
    sites_events_every_minutes: Mapped[int] = mapped_column(
        Integer, default=30, server_default="30"
    )
    sites_events_read_at: Mapped[datetime | None] = mapped_column(DateTime)
    sites_events_full_at: Mapped[datetime | None] = mapped_column(DateTime)
    sites_events_tried_at: Mapped[datetime | None] = mapped_column(DateTime)
    sites_events_error: Mapped[str | None] = mapped_column(Text)
    # Building ids the last read named that this app doesn't have (skipped).
    sites_events_skipped: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    # Nearby emergency places (services/ra/nearby.py, Sites configuration): the hospitals, police
    # and fire stations OpenStreetMap has within nearby_radius_km of a building's pin, at most
    # nearby_per_kind of each, as starting data for its emergency contacts.
    nearby_enabled: Mapped[bool] = mapped_column(Boolean, default=True, server_default="1")
    nearby_radius_km: Mapped[Decimal] = mapped_column(
        Numeric(4, 1), default=Decimal("5.0"), server_default="5.0"
    )
    nearby_per_kind: Mapped[int] = mapped_column(Integer, default=3, server_default="3")
    # The night read of the emergency places of every city (services/ra/emergency_places.py): on or
    # off, the credits it and an urgent read of a new city may spend a day, and how many days a
    # city's places are kept before they are read again. The times are of the last read (any
    # city), the last try, the pause after a 429 or a refused key, and the last error.
    emergency_night_enabled: Mapped[bool] = mapped_column(Boolean, default=True, server_default="1")
    emergency_night_credits: Mapped[int] = mapped_column(
        Integer, default=1000, server_default="1000"
    )
    emergency_urgent_credits: Mapped[int] = mapped_column(
        Integer, default=300, server_default="300"
    )
    emergency_refresh_days: Mapped[int] = mapped_column(Integer, default=30, server_default="30")
    emergency_read_at: Mapped[datetime | None] = mapped_column(DateTime)
    emergency_tried_at: Mapped[datetime | None] = mapped_column(DateTime)
    emergency_wait_until: Mapped[datetime | None] = mapped_column(DateTime)
    emergency_error: Mapped[str | None] = mapped_column(Text)
    # The Sites admin's values of the emergency places, pulled back from the Sites app
    # (services/ra/sites_places.py): the last good read, the last full read, the last try and
    # the last error.
    sites_places_read_at: Mapped[datetime | None] = mapped_column(DateTime)
    sites_places_full_at: Mapped[datetime | None] = mapped_column(DateTime)
    sites_places_tried_at: Mapped[datetime | None] = mapped_column(DateTime)
    sites_places_error: Mapped[str | None] = mapped_column(Text)
    updated_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    updated_at: Mapped[datetime | None] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now()
    )

    updated_by = relationship("User")


class RaDiagram(db.Model):
    """A chart shown beside the location profile: the recovery team structure or the location
    call tree, per kind. Without a row the picture of the HO workbook's LCP sheet is shown;
    BCM replaces it in Administration > RA configuration > Team diagrams."""

    __tablename__ = "ra_diagrams"
    __table_args__ = (UniqueConstraint("kind", "diagram", name="uq_ra_diagrams_kind_diagram"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(16))
    diagram: Mapped[str] = mapped_column(String(32))
    filename: Mapped[str] = mapped_column(String(255))
    content_type: Mapped[str] = mapped_column(String(100))
    width: Mapped[int] = mapped_column(Integer)
    height: Mapped[int] = mapped_column(Integer)
    size: Mapped[int] = mapped_column(Integer)
    sha256: Mapped[str] = mapped_column(String(64))
    data: Mapped[bytes] = deferred(
        mapped_column(LargeBinary().with_variant(mysql.MEDIUMBLOB(), "mysql"), nullable=False)
    )
    updated_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    updated_at: Mapped[datetime | None] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now()
    )

    updated_by = relationship("User")


class RaMigrationRun(db.Model):
    """One run of Administration > RA migration: who, when, and what happened to each workbook
    (`result`: imported / skipped / failed rows). `undone_at`: the run was reversed."""

    __tablename__ = "ra_migration_runs"

    id: Mapped[int] = mapped_column(primary_key=True)
    created_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    imported: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    skipped: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    failed: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    result: Mapped[list | None] = mapped_column(JSON)
    # False while workbooks are still being added.
    finished: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    undone_at: Mapped[datetime | None] = mapped_column(DateTime)
    undone_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))

    created_by = relationship("User", foreign_keys=[created_by_id])
    undone_by = relationship("User", foreign_keys=[undone_by_id])
