"""Task Management: the buildings and disasters waiting for someone else's approval
(four-eyes), and the emails that keep them moving.

- A new building (or branch), a building's deactivation and a declared disaster wait for a
  user with `sites.approve` other than who asked (BCM admin may decide their own).
- When one starts waiting, every approver but the requester is emailed at once.
- `flask ra run-reminders` (every 30 minutes) then reminds the approvers:
  - a building after `reminder_after_days` working days, then every `reminder_every_days`, and
    escalates once to BCM (`ra.manage`) and the extra addresses after `escalate_after_days`,
    inside the sending window, the same rules as a waiting sign-off step;
  - a disaster every `incident_reminder_hours`, and escalates once after
    `incident_escalate_hours`, at any hour: a disaster can't wait for office hours.
- "Remind now" on Task Management sends a reminder at once; it counts as one.
- While the Sites menu is off (Administration > Menus, `menus.sites_shown`), disasters and
  incidents send nothing: no email when one is declared, no reminder, no escalation. Buildings
  are RA's and keep theirs. Switched back on, a waiting event gets one reminder at the next run
  (and its escalation, once, if already due), then the normal interval: no catch-up burst.
Every reminder is counted on the record (`approval_reminders_sent`, `approval_reminded_at`,
`approval_escalated_at`) and logged as RA activity, so a second run sends nothing new.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime
from html import escape

from flask import current_app
from sqlalchemy import or_

from ...extensions import db
from ...models import RaCrisisEvent, RaLocation, User
from ..admin import mail, rbac
from ..menus import sites_shown
from ..scca.workdays import in_window, now_utc, working_days_between
from . import activity
from .access import APPROVE, MASTER

logger = logging.getLogger(__name__)

KIND_NOUNS = {"head_office": "building", "branch": "branch"}
ACTIONS = {
    "register": "New {noun}",
    "deactivate": "Make inactive",
}


@dataclass
class Task:
    """One record waiting for approval, as Task Management lists it."""

    type: str  # building or disaster
    record: RaLocation | RaCrisisEvent
    action: str  # register, deactivate or declare
    requested_by: User | None
    requested_at: datetime | None
    working_days: int
    hours: float
    reminders_sent: int
    reminded_at: datetime | None
    escalated_at: datetime | None


# --- who approves -------------------------------------------------------------------------


def approvers(exclude: User | None = None) -> list[User]:
    """Active users who may approve buildings and disasters, except `exclude` (who asked)."""
    rows = db.session.scalars(
        db.select(User).where(User.id.in_(rbac.users_with(APPROVE)), User.is_active)
    )
    return [user for user in rows if exclude is None or user.id != exclude.id]


def bcm_users() -> list[User]:
    return list(
        db.session.scalars(
            db.select(User).where(User.id.in_(rbac.users_with("ra.manage")), User.is_active)
        )
    )


# --- the waiting list ---------------------------------------------------------------------


def _building_task(location: RaLocation, now: datetime) -> Task:
    since = location.requested_at or location.created_at
    return Task(
        type="building",
        record=location,
        action=location.approval_action or "register",
        requested_by=location.requested_by,
        requested_at=since,
        working_days=working_days_between(since, now),
        hours=_hours(since, now),
        reminders_sent=location.approval_reminders_sent or 0,
        reminded_at=location.approval_reminded_at,
        escalated_at=location.approval_escalated_at,
    )


def _incident_task(event: RaCrisisEvent, now: datetime) -> Task:
    since = event.created_at
    return Task(
        type="incident",
        record=event,
        action="declare",
        requested_by=event.declared_by,
        requested_at=since,
        working_days=working_days_between(since, now),
        hours=_hours(since, now),
        reminders_sent=event.approval_reminders_sent or 0,
        reminded_at=event.approval_reminded_at,
        escalated_at=event.approval_escalated_at,
    )


def _hours(since: datetime | None, now: datetime) -> float:
    if since is None:
        return 0.0
    return max((now - since).total_seconds() / 3600, 0.0)


def pending_buildings():
    return db.select(RaLocation).where(
        RaLocation.approval_status == "pending", RaLocation.deleted_at.is_(None)
    )


def pending_incidents():
    return db.select(RaCrisisEvent).where(
        RaCrisisEvent.status == "pending", RaCrisisEvent.deleted_at.is_(None)
    )


def tasks(
    type_: str | None = None,
    kind: str | None = None,
    q: str | None = None,
    now: datetime | None = None,
) -> list[Task]:
    """Everything waiting for approval, longest waiting first. Disasters first: they are urgent."""
    now = now or now_utc()
    found: list[Task] = []
    like = f"%{q}%" if q else None
    if type_ in (None, "incident") and kind is None:
        query = pending_incidents()
        if like:
            query = query.outerjoin(RaLocation, RaLocation.id == RaCrisisEvent.location_id).where(
                or_(
                    RaCrisisEvent.ref_no.ilike(like),
                    RaCrisisEvent.description.ilike(like),
                    RaLocation.name.ilike(like),
                )
            )
        found += [_incident_task(row, now) for row in db.session.scalars(query)]
    if type_ in (None, "building", "register", "deactivate"):
        query = pending_buildings()
        if type_ in ("register", "deactivate"):
            query = query.where(RaLocation.approval_action == type_)
        if kind:
            query = query.where(RaLocation.kind == kind)
        if like:
            query = query.where(or_(RaLocation.name.ilike(like), RaLocation.code.ilike(like)))
        found += [_building_task(row, now) for row in db.session.scalars(query)]
    found.sort(key=lambda task: (task.type != "incident", task.requested_at or now))
    return found


def counts(now: datetime | None = None) -> dict[str, int]:
    rows = tasks(now=now)
    return {
        "total": len(rows),
        "register": sum(task.action == "register" for task in rows),
        "deactivate": sum(task.action == "deactivate" for task in rows),
        "incident": sum(task.type == "incident" for task in rows),
    }


def find(type_: str, record_id: int) -> Task | None:
    now = now_utc()
    if type_ == "incident":
        row = db.session.scalars(pending_incidents().where(RaCrisisEvent.id == record_id)).first()
        return _incident_task(row, now) if row else None
    row = db.session.scalars(pending_buildings().where(RaLocation.id == record_id)).first()
    return _building_task(row, now) if row else None


# --- emails -------------------------------------------------------------------------------


def _base() -> str:
    return current_app.config["PUBLIC_BASE_URL"]


CRISIS_PATHS = {"disaster": "/disasters", "incident": "/incidents"}


def _noun(event: RaCrisisEvent) -> str:
    """ "disaster" or "incident", by its hazard (services/ra/crisis.py)."""
    from .crisis import noun

    return noun(event)


def link(task_or_record) -> str:
    record = getattr(task_or_record, "record", task_or_record)
    if isinstance(record, RaCrisisEvent):
        return f"{CRISIS_PATHS[_noun(record)]}/{record.id}"
    # A building is reviewed in Administration > Master building.
    return f"/admin/buildings/{record.id}"


def title(task: Task) -> str:
    record = task.record
    if task.type == "incident":
        place = record.location.name if record.location else "a map point"
        return f"{_noun(record).capitalize()} {record.ref_no} at {place}"
    noun = KIND_NOUNS.get(record.kind, "building")
    label = ACTIONS.get(task.action, "New {noun}").format(noun=noun)
    return f"{label}: {record.name}"


def _details(task: Task) -> str:
    record = task.record
    who = task.requested_by
    by = escape((who.display_name or who.email) if who else "Someone")
    if task.type == "incident":
        from .crisis import hazard_label

        lines = [
            f"<b>Hazard:</b> {escape(hazard_label(record.hazard_code))}",
            f"<b>Radius:</b> {record.radius_m / 1000:g} km",
            f"<b>Declared by:</b> {by}",
        ]
        if record.description:
            lines.append(f"<b>What is happening:</b> {escape(record.description)}")
    else:
        lines = [
            f"<b>{KIND_NOUNS.get(record.kind, 'building').capitalize()}:</b>"
            f" {escape(record.name)} ({escape(record.code or '—')})",
            f"<b>Asked by:</b> {by}",
        ]
        if record.address:
            lines.append(f"<b>Address:</b> {escape(record.address)}")
    return "<p>" + "<br>".join(lines) + "</p>"


def _send(to: list[User], subject: str, body: str, extra: list[str] | None = None, related=None):
    addresses = sorted(
        {user.email for user in to if user.email}
        | {address.strip().lower() for address in (extra or []) if address and "@" in address}
    )
    if not addresses:
        return False
    try:
        return bool(mail.send(addresses, subject, body, related=related))
    except Exception as error:  # noqa: BLE001 (never block the request or the run)
        logger.warning("Could not send the RA approval email to %s: %s", addresses, error)
        return False


def _email(task: Task, recipients: list[User], intro: str, subject: str, extra=None) -> bool:
    if task.type == "building":
        # Its link opens Master building: only who may open it is told.
        masters = set(db.session.scalars(rbac.users_with(MASTER)))
        recipients = [user for user in recipients if user.id in masters]
    body = mail.layout(
        title(task),
        f"<p>{intro}</p>{_details(task)}"
        f'<p>All waiting approvals are on <a href="{_base()}/tasks">Task Management</a>.</p>',
        f"{_base()}{link(task)}",
        "Open it to approve or reject",
    )
    return _send(recipients, subject, body, extra, related=task.record)


def notify_new(task: Task) -> bool:
    """At once, to every approver but the requester. Not for a disaster or incident while the
    Sites menu is off."""
    if task.type == "incident" and not sites_shown():
        skipped = "Sites menu off"
        activity.record(
            "approval_notice_sent", None, task.record, task=task.action, sent=False, skipped=skipped
        )
        db.session.commit()
        return False
    if task.type == "incident":
        noun = _noun(task.record)
        intro = f"A {noun} was declared and waits for your approval before it shows as open."
        subject = f"Approve the {noun}: {title(task)}"
    else:
        intro = "This waits for your approval. Someone other than who asked approves it."
        subject = f"Waiting for your approval: {title(task)}"
    sent = _email(task, approvers(exclude=task.requested_by), intro, subject)
    activity.record("approval_notice_sent", None, task.record, task=task.action, sent=sent)
    db.session.commit()
    return sent


def building_requested(location: RaLocation) -> bool:
    task = find("building", location.id)
    return notify_new(task) if task else False


def incident_declared(event: RaCrisisEvent) -> bool:
    task = find("incident", event.id)
    return notify_new(task) if task else False


def _waited(task: Task) -> str:
    if task.type == "incident":
        hours = int(task.hours)
        return f"{hours} hour{'s' if hours != 1 else ''}"
    days = task.working_days
    return f"{days} working day{'s' if days != 1 else ''}"


def _count(task: Task, now: datetime) -> None:
    record = task.record
    record.approval_reminders_sent = (record.approval_reminders_sent or 0) + 1
    record.approval_reminded_at = now


def remind(task: Task, actor: User | None = None, now: datetime | None = None) -> bool:
    """A reminder to the approvers (not the requester). From Task Management when `actor` is
    set; it counts as a reminder."""
    now = now or now_utc()
    if actor is not None:
        who = escape(actor.display_name or actor.email or "BCM")
        intro = f"{who} asks you to decide on this. It has waited {_waited(task)}."
        subject = f"Reminder from BCM: {title(task)}"
    else:
        intro = f"This has waited <b>{_waited(task)}</b> for your approval."
        subject = f"Reminder: {title(task)} waits for approval"
    sent = _email(task, approvers(exclude=task.requested_by), intro, subject)
    _count(task, now)
    activity.record(
        "approval_reminder_sent", actor, task.record, task=task.action, waited=_waited(task)
    )
    return sent


def escalate(task: Task, extra: list[str], now: datetime) -> bool:
    intro = (
        f"This has waited <b>{_waited(task)}</b> and nobody has approved or rejected it."
        " BCM, please follow it up."
    )
    recipients = {user.id: user for user in approvers(exclude=task.requested_by) + bcm_users()}
    sent = _email(task, list(recipients.values()), intro, f"Escalation: {title(task)} waits", extra)
    task.record.approval_escalated_at = now
    activity.record("approval_escalated", None, task.record, task=task.action, waited=_waited(task))
    return sent


# --- scheduled reminders (reminders.run) ----------------------------------------------------


@dataclass
class ApprovalRun:
    reminded: int = 0
    escalated: int = 0


def _due(task: Task, now: datetime, every_days: int | None, every_hours: int | None) -> bool:
    if task.reminders_sent == 0 or task.reminded_at is None:
        return True
    if every_hours is not None:
        return _hours(task.reminded_at, now) >= every_hours
    return working_days_between(task.reminded_at, now) >= (every_days or 1)


def run(config, now: datetime | None = None, *, ignore_window: bool = False) -> ApprovalRun:
    """Remind and escalate what waits for approval. Disasters at any hour, and only while the
    Sites menu is on; buildings inside the sending window, like the sign-off reminders, either
    way. At most one reminder per record per run, so switching Sites back on sends no burst."""
    now = now or now_utc()
    result = ApprovalRun()
    extra = list(config.extra_escalation_emails or [])
    every_hours = max(int(config.incident_reminder_hours or 1), 1)
    escalate_hours = max(int(config.incident_escalate_hours or 4), 1)
    window = ignore_window or in_window(now, config.window_start_hour, config.window_end_hour)
    sites = sites_shown()
    for task in tasks(type_=None if sites else "building", now=now):
        if task.type == "incident":
            if task.escalated_at is None and task.hours >= escalate_hours:
                escalate(task, extra, now)
                result.escalated += 1
            if task.hours >= every_hours and _due(task, now, None, every_hours):
                remind(task, now=now)
                result.reminded += 1
            continue
        if not window:
            continue
        if task.escalated_at is None and task.working_days >= config.escalate_after_days:
            escalate(task, extra, now)
            result.escalated += 1
        if task.working_days >= config.reminder_after_days and _due(
            task, now, config.reminder_every_days, None
        ):
            remind(task, now=now)
            result.reminded += 1
    db.session.flush()
    return result


def view(task: Task, user: User | None, permissions) -> dict:
    """A task as Task Management shows it."""
    from . import crisis, locations

    record = task.record
    who = task.requested_by
    if task.type == "incident":
        can = crisis.approval_actions(record, user, permissions)
        place = record.location
        item = {
            "name": place.name if place else "Map point",
            "ref": record.ref_no,
            "kind": place.kind if place else None,
            "hazard": crisis.hazard_label(record.hazard_code),
            "crisis_type": crisis.noun(record),
        }
    else:
        can = locations.approval_actions(record, user, permissions)
        item = {
            "name": record.name,
            "ref": record.code,
            "kind": record.kind,
            "hazard": None,
            "crisis_type": None,
        }
    return {
        "type": task.type,
        "id": record.id,
        "action": task.action,
        **item,
        "title": title(task),
        "url": link(task),
        "requested_by": (who.display_name or who.email) if who else None,
        "requested_at": task.requested_at.isoformat() + "Z" if task.requested_at else None,
        "working_days_waiting": task.working_days,
        "hours_waiting": round(task.hours, 1),
        "reminders_sent": task.reminders_sent,
        "last_reminded_at": task.reminded_at.isoformat() + "Z" if task.reminded_at else None,
        "escalated_at": task.escalated_at.isoformat() + "Z" if task.escalated_at else None,
        "can_decide": bool(can.get("approve")),
        "own": bool(can.get("own")),
    }
