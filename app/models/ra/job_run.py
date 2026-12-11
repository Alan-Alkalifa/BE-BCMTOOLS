"""One run of the scheduled RA job (`flask ra run-reminders`, both modules), so the RA and RA
Branch BCM Control Centers can tell BCM Admin whether the reminder scheduler is running, as
SCCA's `scca_job_runs`."""

from datetime import datetime

from sqlalchemy import JSON, DateTime, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from ...extensions import db


class RaJobRun(db.Model):  # type: ignore[name-defined]  # db.Model is dynamic
    """A job's start and end (naive UTC), what it sent (`result`), why it sent nothing
    (`skipped`, e.g. outside the sending window) or the error that stopped it."""

    __tablename__ = "ra_job_runs"

    id: Mapped[int] = mapped_column(primary_key=True)
    job: Mapped[str] = mapped_column(String(40), index=True)
    started_at: Mapped[datetime] = mapped_column(DateTime, index=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime)
    result: Mapped[dict | None] = mapped_column(JSON)
    skipped: Mapped[str | None] = mapped_column(String(255))
    error: Mapped[str | None] = mapped_column(Text)
