"""The crisis playbook: BCM's standard steps per hazard, in three phases (right away,
within the first hours, recovery). The module ships starter steps; they show as not reviewed
until someone with ra.manage saves the hazard's steps."""

from __future__ import annotations

from ...errors import ValidationFailed
from ...extensions import db
from ...models import RaPlaybook, RaPlaybookStep, User
from ...models.ra import PLAYBOOK_PHASES
from . import activity, crisis


def get(code: str) -> RaPlaybook | None:
    return db.session.scalar(db.select(RaPlaybook).where(RaPlaybook.hazard_code == code))


def all_by_code() -> dict[str, RaPlaybook]:
    return {row.hazard_code: row for row in db.session.scalars(db.select(RaPlaybook))}


def steps(playbook: RaPlaybook | None) -> dict[str, list[str]]:
    grouped: dict[str, list[str]] = {phase: [] for phase in PLAYBOOK_PHASES}
    for step in playbook.steps if playbook else ():
        grouped[step.phase].append(step.text)
    return grouped


def save(code: str, items, user: User | None) -> RaPlaybook:
    if code not in crisis.hazards():
        raise ValidationFailed({"hazard_code": "Not an RA hazard."})
    playbook = get(code)
    if playbook is None:
        playbook = RaPlaybook(hazard_code=code)
        db.session.add(playbook)
    playbook.steps = []
    counters = dict.fromkeys(PLAYBOOK_PHASES, 0)
    for item in items:
        counters[item.phase] += 1
        playbook.steps.append(
            RaPlaybookStep(
                phase=item.phase,
                phase_order=PLAYBOOK_PHASES.index(item.phase),
                seq=counters[item.phase],
                text=item.text,
            )
        )
    playbook.reviewed = True
    playbook.updated_by = user
    activity.record("guidebook_updated", user, playbook, hazard=code, steps=sum(counters.values()))
    db.session.commit()
    return playbook
