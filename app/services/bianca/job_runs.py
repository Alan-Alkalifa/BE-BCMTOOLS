"""Records of the scheduled BIA jobs (`bianca_job_runs`), read by the BCM Control Center's
Reminder and email health panel. The scheduler runs `flask bianca run-reminders` every 30 minutes;
a run that sends nothing (outside the sending window, reminders off) is still a run."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any

from ...extensions import db
from ...models import BiancaJobRun
from ..scca.workdays import now_utc

REMINDERS = "bianca.run_reminders"
KEEP_DAYS = 90


def run(job: str, work: Callable[[], Any], now: Callable[[], datetime] = now_utc) -> Any:
    """Run `work` and record it as one run of `job`: its result (`as_dict()` when it has one),
    why it was skipped, or the error that stopped it (the error is raised again)."""
    row = BiancaJobRun(job=job, started_at=now())
    try:
        outcome = work()
    except Exception as error:
        db.session.rollback()
        row.finished_at, row.error = now(), f"{type(error).__name__}: {error}"[:2000]
        db.session.add(row)
        db.session.commit()
        raise
    detail = outcome.as_dict() if hasattr(outcome, "as_dict") else None
    if isinstance(detail, dict):
        detail.pop("skipped", None)
    skipped = getattr(outcome, "skipped", None)
    row.skipped = str(skipped)[:255] if skipped else None
    row.result = detail
    row.finished_at = now()
    db.session.add(row)
    _prune(row.started_at)
    db.session.commit()
    return outcome


def _prune(today: datetime) -> None:
    """Keep 90 days of runs: at every 30 minutes that is about 4,300 rows."""
    db.session.execute(
        db.delete(BiancaJobRun).where(BiancaJobRun.started_at < today - timedelta(days=KEEP_DAYS))
    )


def last(job: str = REMINDERS) -> BiancaJobRun | None:
    return db.session.scalars(
        db.select(BiancaJobRun).where(BiancaJobRun.job == job).order_by(BiancaJobRun.id.desc())
    ).first()


def last_completed(job: str = REMINDERS) -> BiancaJobRun | None:
    """The last run that ran through (not skipped, no error)."""
    return db.session.scalars(
        db.select(BiancaJobRun)
        .where(
            BiancaJobRun.job == job, BiancaJobRun.skipped.is_(None), BiancaJobRun.error.is_(None)
        )
        .order_by(BiancaJobRun.id.desc())
    ).first()
